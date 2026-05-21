import json
import re
import random
import requests
import os
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
from playwright_stealth import stealth_async
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(title="Meta Ads Tool", version="2.0")

# ──── الأمان والإعدادات ────────────────────────────────────
SECURE_MODE = os.getenv("SECURE_MODE", "True").lower() == "true"
CARDS_SOURCE = os.getenv("CARDS_SOURCE_URL", "")

Path("templates").mkdir(exist_ok=True)
templates = Jinja2Templates(directory="templates")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["localhost", "127.0.0.1"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ──── معالجة الكوكيز المرن ────────────────────────────────────
def parse_cookies(cookies_input: str | list | dict) -> List[Dict]:
    """
    قبول الكوكيز بأي صيغة:
    - JSON array: [{"name": "c_user", "value": "123"}]
    - JSON object: {"c_user": "123"}
    - نص خام: c_user=123; ps=456
    """
    try:
        if isinstance(cookies_input, str):
            # جرب JSON أولاً
            if cookies_input.strip().startswith('['):
                return json.loads(cookies_input)
            elif cookies_input.strip().startswith('{'):
                obj = json.loads(cookies_input)
                return [{"name": k, "value": v, "domain": ".facebook.com"} for k, v in obj.items()]
            else:
                # نص خام: key=value; key=value
                result = []
                for pair in cookies_input.split(';'):
                    if '=' in pair:
                        k, v = pair.strip().split('=', 1)
                        result.append({"name": k.strip(), "value": v.strip(), "domain": ".facebook.com"})
                return result
        elif isinstance(cookies_input, dict):
            return [{"name": k, "value": v, "domain": ".facebook.com"} for k, v in cookies_input.items()]
        elif isinstance(cookies_input, list):
            return cookies_input
    except Exception as e:
        raise ValueError(f"صيغة الكوكيز غير صحيحة: {str(e)}")


async def get_stealth_browser(playwright, cookies: List[Dict], proxy: Optional[str] = None):
    """إنشاء متصفح بصيغة stealth مع الكوكيز"""
    proxy_cfg = None
    if proxy:
        parts = proxy.split(':')
        if len(parts) == 4:
            proxy_cfg = {
                'server': f'http://{parts[0]}:{parts[1]}',
                'username': parts[2],
                'password': parts[3]
            }
        elif len(parts) == 2:
            proxy_cfg = {'server': f'http://{parts[0]}:{parts[1]}'}

    browser = await playwright.chromium.launch(
        headless=True,
        args=[
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-blink-features=AutomationControlled',
            '--disable-gpu',
            '--lang=ar-EG',
            '--window-size=1920,1080',
            '--disable-extensions'
        ],
        ignore_default_args=['--enable-automation']
    )

    ctx = await browser.new_context(
        proxy=proxy_cfg,
        user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        viewport={'width': 1920, 'height': 1080},
        locale='ar-EG',
        timezone_id='Africa/Cairo',
    )

    if cookies:
        await ctx.add_cookies(cookies)

    return browser, ctx


# ──── API: التحقق واستخراج التوكن ──────────────────────────
@app.post("/api/verify_and_extract")
async def verify_and_extract(request: Request):
    """استخراج التوكن والحسابات من الكوكيز"""
    data = await request.json()
    cookies_raw = data.get("cookies", "")
    proxy = data.get("proxy", "").strip() or None

    try:
        cookies = parse_cookies(cookies_raw)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}

    browser = None
    try:
        async with async_playwright() as p:
            browser, ctx = await get_stealth_browser(p, cookies, proxy)
            page = await ctx.new_page()
            await stealth_async(page)

            try:
                await page.goto('https://www.facebook.com/ads/manager/',
                              wait_until='domcontentloaded', timeout=30000)
                await page.wait_for_timeout(4000)

                # التحقق من الدخول
                if 'login' in page.url or 'checkpoint' in page.url:
                    return {"ok": False, "reason": "كوكيز منتهية أو حساب محظور"}

                # استخراج التوكن
                token = await page.evaluate('''() => {
                    try {
                        const token = document.querySelector('script')?.textContent
                            ?.match(/"accessToken":"([^"]+)"/)?.[1];
                        return token || localStorage.getItem('token') || null;
                    } catch(e) { return null; }
                }''')

                # استخراج الحسابات الإعلانية
                content = await page.content()
                accounts = list(set(re.findall(r'act_(\d+)', content)))
                name_match = re.search(r'<title>([^<]+)</title>', content)
                name = name_match.group(1).replace('Facebook', '').strip() if name_match else 'مستخدم'

                result = {
                    "ok": True,
                    "name": name,
                    "token": token,
                    "accounts": [f"act_{a}" for a in accounts],
                }

                # ✅ حذف البيانات الحساسة من الذاكرة
                del cookies, cookies_raw

                return result

            finally:
                await browser.close() if browser else None

    except Exception as e:
        return {"ok": False, "reason": f"خطأ: {str(e)[:100]}"}


# ──── API: استخراج معلومات المنشور ────────────────────────
@app.post("/api/extract_post_info")
async def extract_post_info(request: Request):
    """استخراج معرف المنشور والصفحة من الرابط"""
    data = await request.json()
    url = data.get("url", "").strip()
    token = data.get("token", "")

    if not url:
        return {"ok": False, "reason": "الرجاء إدخال رابط المنشور"}

    post_id = None
    page_id = None
    page_slug = None

    try:
        # جرب الأنماط المختلفة
        patterns = [
            (r'story_fbid=(\d+).*?[&?]id=(\d+)', (1, 2)),
            (r'facebook\.com/(?:groups/\d+/)?([^/]+)/(?:posts|videos|photos)/(\d+)', (1, 2, True)),
            (r'[?&]fbid=(\d+)', (1,)),
            (r'/reel/(\d+)', (1,)),
        ]

        for pattern, groups in patterns:
            m = re.search(pattern, url)
            if m:
                if len(groups) == 2:
                    post_id, page_id = m.group(groups[0]), m.group(groups[1])
                elif len(groups) == 3:
                    page_slug, post_id = m.group(groups[0]), m.group(groups[1])
                else:
                    post_id = m.group(groups[0])
                break

        if not post_id:
            return {"ok": False, "reason": "لم يتم التعرف على صيغة الرابط"}

        # حل page_slug إلى page_id
        if page_slug and not page_id and token:
            try:
                res = requests.get(
                    f"https://graph.facebook.com/v18.0/{page_slug}",
                    params={"fields": "id,name", "access_token": token},
                    timeout=10
                ).json()
                if "id" in res:
                    page_id = res["id"]
            except:
                pass

        return {
            "ok": True,
            "post_id": post_id,
            "page_id": page_id or "",
            "page_slug": page_slug or ""
        }

    except Exception as e:
        return {"ok": False, "reason": f"خطأ: {str(e)[:100]}"}


# ──── API: إضافة البطاقات ────────────────────────────────
@app.post("/api/add_cards")
async def add_cards(request: Request):
    """ربط البطاقات (آلي أو يدوي)"""
    data = await request.json()
    cookies_raw = data.get("cookies", "")
    proxy = data.get("proxy", "").strip() or None
    ad_account = data.get("ad_account", "")
    mode = data.get("mode", "manual")  # "auto" | "manual"
    cards_text = data.get("cards_text", "").strip()

    try:
        cookies = parse_cookies(cookies_raw)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}

    # الوضع التلقائي
    if mode == "auto":
        if not CARDS_SOURCE:
            return {"ok": False, "reason": "لم يتم تكوين مصدر البطاقات"}
        try:
            resp = requests.get(CARDS_SOURCE, timeout=10)
            if resp.status_code != 200:
                return {"ok": False, "reason": f"فشل جلب البطاقات: {resp.status_code}"}
            lines = [l.strip() for l in resp.text.strip().splitlines() if l.strip()]
            if not lines:
                return {"ok": False, "reason": "قائمة البطاقات فارغة"}
            cards_text = random.choice(lines)
        except Exception as e:
            return {"ok": False, "reason": f"خطأ جلب البطاقات: {str(e)[:50]}"}

    if not cards_text:
        return {"ok": False, "reason": "لا توجد بطاقات للربط"}

    results = []
    browser = None

    try:
        async with async_playwright() as p:
            browser, ctx = await get_stealth_browser(p, cookies, proxy)
            page = await ctx.new_page()
            await stealth_async(page)

            try:
                act_id = ad_account.replace('act_', '')
                await page.goto(
                    f'https://www.facebook.com/ads/manager/account_settings/account_billing/?act={act_id}',
                    wait_until='domcontentloaded',
                    timeout=40000
                )
                await page.wait_for_timeout(5000)

                # محاولة النقر على زر إضافة طريقة دفع
                try:
                    btn = await page.query_selector(
                        'div[role="button"]:has-text("إضافة طريقة دفع"), div[role="button"]:has-text("Add Payment Method")'
                    )
                    if btn:
                        await btn.click()
                        await page.wait_for_timeout(3000)
                except:
                    pass

                # معالجة البطاقات
                for line in cards_text.strip().split('\n'):
                    line = line.strip()
                    if not line:
                        continue

                    parts = line.split('|')
                    if len(parts) < 4:
                        results.append({"card": line[:20], "status": "❌ صيغة خاطئة"})
                        continue

                    card_num = parts[0].strip()
                    mm = parts[1].strip()
                    yyyy = parts[2].strip()
                    cvv = parts[3].strip()

                    try:
                        inp = await page.query_selector(
                            'input[name="card_number"], input[aria-label*="card"]'
                        )
                        if inp:
                            await inp.fill(card_num)
                            await page.wait_for_timeout(1000)
                            label = (f"🤖 " if mode == "auto" else "") + card_num[:6] + "****" + card_num[-4:]
                            results.append({"card": label, "status": "⚠️ تم الإدخال"})
                        else:
                            results.append({"card": card_num[:10], "status": "❌ لم يتم العثور على الحقل"})
                    except Exception as e:
                        results.append({"card": card_num[:10], "status": f"❌ {str(e)[:20]}"})

                # ✅ حذف البيانات الحساسة
                del cookies, cookies_raw, cards_text

                return {"ok": True, "results": results}

            finally:
                await browser.close() if browser else None

    except Exception as e:
        return {"ok": False, "reason": f"خطأ: {str(e)[:100]}"}


# ──── API: إنشاء الإعلان ────────────────────────────────
@app.post("/api/create_ad")
async def create_ad(request: Request):
    """إنشاء إعلان متوقف بدون تخزين البيانات"""
    data = await request.json()
    token = data.get("token", "")
    ad_account = data.get("ad_account", "")
    page_id = data.get("page_id", "")
    post_id = data.get("post_id", "")
    daily_budget = float(data.get("budget", 10))
    days = int(data.get("days", 0))
    objective = data.get("objective", "OUTCOME_ENGAGEMENT")
    traffic_url = data.get("traffic_url", "")

    if not all([token, ad_account, page_id, post_id]):
        return {"ok": False, "reason": "بيانات ناقصة"}

    headers = {"Authorization": f"Bearer {token}"}
    act_id = ad_account.replace('act_', '')
    base = f"https://graph.facebook.com/v18.0/act_{act_id}"
    ts = datetime.now().strftime('%H%M%S')

    goal_map = {
        "OUTCOME_TRAFFIC": "LINK_CLICKS",
        "OUTCOME_ENGAGEMENT": "POST_ENGAGEMENT",
        "OUTCOME_AWARENESS": "REACH",
        "OUTCOME_LEADS": "LEAD_GENERATION",
        "OUTCOME_SALES": "OFFSITE_CONVERSIONS",
    }
    opt_goal = goal_map.get(objective, "POST_ENGAGEMENT")

    try:
        # إنشاء الحملة
        camp_res = requests.post(f"{base}/campaigns", headers=headers, data={
            "name": f"Camp_{ts}",
            "objective": objective,
            "status": "PAUSED",
            "special_ad_categories": "[]"
        }, timeout=15).json()

        if "id" not in camp_res:
            error_msg = camp_res.get("error", {}).get("message", str(camp_res))
            return {"ok": False, "reason": f"خطأ الحملة: {error_msg}"}

        camp_id = camp_res["id"]

        # الاستهداف: دول فقط، بدون مدن
        targeting_json = json.dumps({
            "geo_locations": {
                "countries": data.get("countries", ["EG"])
            }
        })

        # إنشاء المجموعة الإعلانية
        adset_data = {
            "name": f"AdSet_{ts}",
            "campaign_id": camp_id,
            "billing_event": "IMPRESSIONS",
            "optimization_goal": opt_goal,
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            "targeting": targeting_json,
            "status": "PAUSED"
        }

        if days > 0:
            lifetime = int(daily_budget * days * 100)
            end_time = (datetime.now() + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%S+0000')
            adset_data["lifetime_budget"] = lifetime
            adset_data["end_time"] = end_time
        else:
            adset_data["daily_budget"] = int(daily_budget * 100)

        adset_res = requests.post(f"{base}/adsets", headers=headers, data=adset_data, timeout=15).json()

        if "id" not in adset_res:
            error_msg = adset_res.get("error", {}).get("message", str(adset_res))
            return {"ok": False, "reason": f"خطأ المجموعة: {error_msg}"}

        adset_id = adset_res["id"]

        # إنشاء الإعلان
        creative = json.dumps(
            {"object_story_id": f"{page_id}_{post_id}", "link_url": traffic_url}
            if traffic_url else {"object_story_id": f"{page_id}_{post_id}"}
        )

        ad_res = requests.post(f"{base}/ads", headers=headers, data={
            "name": f"Ad_{ts}",
            "adset_id": adset_id,
            "creative": creative,
            "status": "PAUSED"
        }, timeout=15).json()

        if "id" not in ad_res:
            error_msg = ad_res.get("error", {}).get("message", str(ad_res))
            return {"ok": False, "reason": f"خطأ الإعلان: {error_msg}"}

        # ✅ حذف البيانات الحساسة
        del token, headers, data

        return {
            "ok": True,
            "campaign_id": camp_id,
            "adset_id": adset_id,
            "ad_id": ad_res["id"],
            "message": "✅ تم إنشاء الإعلان متوقفاً — اضغط تنشيط"
        }

    except Exception as e:
        return {"ok": False, "reason": f"خطأ: {str(e)[:100]}"}


# ──── API: تنشيط الإعلان ────────────────────────────────
@app.post("/api/activate_ad")
async def activate_ad(request: Request):
    """تنشيط الإعلان والحملة"""
    data = await request.json()
    token = data.get("token", "")
    ad_id = data.get("ad_id", "")
    campaign_id = data.get("campaign_id", "")
    adset_id = data.get("adset_id", "")

    if not token or not ad_id:
        return {"ok": False, "reason": "بيانات ناقصة"}

    headers = {"Authorization": f"Bearer {token}"}
    base = "https://graph.facebook.com/v18.0"

    try:
        # تنشيط الحملة أولاً
        if campaign_id:
            camp_res = requests.post(
                f"{base}/{campaign_id}",
                headers=headers,
                data={"status": "ACTIVE"},
                timeout=10
            ).json()
            if "error" in camp_res:
                return {"ok": False, "reason": f"خطأ الحملة: {camp_res['error'].get('message', '')}"}

        # تنشيط المجموعة
        if adset_id:
            adset_res = requests.post(
                f"{base}/{adset_id}",
                headers=headers,
                data={"status": "ACTIVE"},
                timeout=10
            ).json()
            if "error" in adset_res:
                return {"ok": False, "reason": f"خطأ المجموعة: {adset_res['error'].get('message', '')}"}

        # تنشيط الإعلان
        ad_res = requests.post(
            f"{base}/{ad_id}",
            headers=headers,
            data={"status": "ACTIVE"},
            timeout=10
        ).json()

        if "error" in ad_res:
            return {"ok": False, "reason": f"خطأ الإعلان: {ad_res['error'].get('message', '')}"}

        # ✅ حذف البيانات الحساسة
        del token, headers, data

        return {"ok": True, "message": "✅ تم تنشيط الإعلان — سيظهر في مركز الإعلانات"}

    except Exception as e:
        return {"ok": False, "reason": f"خطأ: {str(e)[:100]}"}


# ──── الواجهة ────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("HOST", "localhost")
    port = int(os.getenv("PORT", 5000))
    uvicorn.run(app, host=host, port=port)
