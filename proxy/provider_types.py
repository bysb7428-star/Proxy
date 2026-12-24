"""Provider names, default routes and shared upstream errors."""

PROVIDER_INFO = {
    "chatgpt": ("ChatGPT", "gpt"),
    "gemini": ("Gemini", "gemini"),
    "deepseek": ("DeepSeek Telegram", "deepseek-telegram"),
    "qwen": ("Qwen", "qwen"),
    "chatgpt_guest": ("ChatGPT Guest", "gpt-guest"),
    "openai_api": ("OpenAI API", "openai-api"),
    "gemini_api": ("Gemini API", "gemini-api"),
    # مزوّدو الضيف المضافون (Gemini Web وDeepAI وGigaChat)؛ إضافة منفصلة
    # لا تمس بروتوكولات الحسابات الأصلية أعلاه.
    "gemini-web": ("Gemini Web", "gemini-web"),
    "deepai": ("DeepAI", "deepai"),
    "giga": ("GigaChat", "giga"),
}

OFFICIAL_APIS = frozenset(("openai_api", "gemini_api"))
# ChatGPT Guest يدعم الآن «متابعة محادثة مختارة» بشكل حقيقي: البروكسي ينشئ
# المحادثة لدى OpenAI ويحفظ معرّفها وعقدة المتابعة ويعيد استخدامها؛ وتبقى
# واجهات API الرسمية وحدها بلا محادثات ثابتة لأنها بلا جلسة ويب أصلاً.
NO_FIXED_CHAT = OFFICIAL_APIS
# مزوّدو الضيف: بلا قوائم محادثات لدى الخدمة، وقوائمهم في اللوحة تأتي من
# المحادثات التي أنشأها البروكسي وحفظها محليًا.
GUEST_CHAT_PROVIDERS = frozenset(("chatgpt_guest", "gemini-web", "deepai", "giga"))


class ProviderError(Exception):
    def __init__(self, message, status=502):
        self.message = message
        self.status = status
        super().__init__(message)
