# الناشر التلقائي على فيسبوك 24/7 (GitHub Actions)

## 1. الأسرار المطلوبة في GitHub
ادخل المستودع (يُفضّل أن يكون **Private**) ← **Settings** ← **Secrets and variables** ← **Actions** ← **New repository secret** وأضف:
- `FB_TOKEN_INTEND` — توكن صفحة اينتند
- `FB_TOKEN_ULUM` — توكن صفحة علوم مي وو
- `FB_TOKEN_TRISTAN` — توكن صفحة تريستن لي
- اختياري للإيميل: `EMAIL_FROM`، `EMAIL_APP_PASSWORD`، `EMAIL_TO`
- اختياري للكوكيز: `YT_COOKIES` (محتوى ملف `cookies.txt`)، `IG_COOKIES` (محتوى ملف `ig_cookies.txt`)

## 2. تعديل القنوات والحسابات
افتح ملف `config.json` وعدّل لكل صفحة:
- `"enabled": true` لتفعيلها
- `"yt_channel"`: رابط قناة يوتيوب
- `"ig_user"`: يوزر إنستغرام (مثل `@username`)
- `"ig_posts"`: `true` أو `false`
- `"ig_stories"`: `true` أو `false`

## 3. التشغيل الأول والتجربة
من تبويب **Actions** ← **Facebook Auto Publisher (24/7)** ← **Run workflow**.
- في أول تشغيل لكل صفحة، إذا كان `"skip_old_first": true` سيسجّل المنشورات القديمة في `seen.json` فقط بدون نشرها.
- بعدها يفحص تلقائياً كل **15 دقيقة** (24/7 حتى لو هاتفك أو Colab مطفي) وينشر أي محتوى جديد فقط.
