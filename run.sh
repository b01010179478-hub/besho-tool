#!/bin/bash

# Meta Ads Tool - سكريبت التشغيل الآمن v2.0

echo "🚀 بدء تشغيل Meta Ads Tool v2.0..."
echo ""

# التحقق من Python
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 غير مثبت"
    exit 1
fi
echo "✅ Python موجود"

# التحقق من pip
if ! command -v pip3 &> /dev/null; then
    echo "❌ pip3 غير مثبت"
    exit 1
fi
echo "✅ pip موجود"

# إنشاء .env من .env.example إذا لم يكن موجوداً
if [ ! -f ".env" ]; then
    echo "📝 إنشاء ملف .env..."
    cp .env.example .env
    echo "⚠️  تحقق من .env وأضف قيمك إذا لزم الأمر"
fi

echo ""
echo "📦 تثبيت المتطلبات..."
pip3 install -q -r requirements.txt

echo "🌐 تثبيت Playwright Chromium..."
playwright install chromium -q

echo ""
mkdir -p templates

if [ ! -f "templates/index.html" ]; then
    if [ -f "index.html" ]; then
        cp index.html templates/
    fi
fi

echo "✅ جميع المتطلبات جاهزة!"
echo ""
echo "🔒 ملاحظات الأمان:"
echo "   • لا يتم حفظ أي بيانات نهائياً"
echo "   • جميع البيانات الحساسة تُحذف بعد العملية"
echo "   • استخدم بدون اتصال انترنت إن أمكن"
echo ""
echo "🌟 بدء التطبيق..."
echo "📍 متاح على: http://localhost:5000"
echo "🔐 تأكد من قفل الشبكة المحلية فقط"
echo ""
echo "للإيقاف: Ctrl+C"
echo ""

python3 app.py
