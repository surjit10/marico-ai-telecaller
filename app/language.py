"""Language support: fixed lines per language, speech locales and mid-call language-switch detection.

* Clear signals are handled in code: an explicit request ("English mein baat karo"), a different Indian
  script, or a full English sentence with no Hindi words switches the session language before the LLM
  runs. Weaker signals are left to the LLM, which can call set_language.
* Fixed lines (greeting, holding, closing) are templates and need no LLM call. Regional-language lines
  should be reviewed by native speakers before use with retailers.
"""
from __future__ import annotations

import re

# ----------------------------------------------------------------------------- fixed lines
GREETINGS: dict[str, str | dict[str, str]] = {
    "Hindi": {
        "roman": "Namaste ji! Main {agent}, Marico ki taraf se digital sales assistant bol raha hoon. "
                 "Kya {shop} se baat ho rahi hai?",
        "devanagari": "नमस्ते जी! मैं {agent}, Marico की तरफ़ से डिजिटल सेल्स असिस्टेंट बोल रहा हूँ। "
                      "क्या {shop} से बात हो रही है?",
    },
    "English": "Hello! This is {agent}, a digital sales assistant calling on behalf of Marico. "
               "Am I speaking with {shop}?",
    "Tamil": "வணக்கம்! நான் {agent}, Marico சார்பில் பேசும் டிஜிட்டல் விற்பனை உதவியாளர். இது {shop} தானா?",
    "Marathi": "नमस्कार! मी {agent}, Marico तर्फे डिजिटल सेल्स असिस्टंट बोलतोय. {shop} शी बोलतोय का?",
    "Gujarati": "નમસ્તે! હું {agent}, Marico તરફથી ડિજિટલ સેલ્સ આસિસ્ટન્ટ બોલું છું. શું {shop} સાથે વાત થઈ રહી છે?",
    "Telugu": "నమస్కారం! నేను {agent}, Marico తరఫున డిజిటల్ సేల్స్ అసిస్టెంట్‌ని. ఇది {shop} నా?",
    "Kannada": "ನಮಸ್ಕಾರ! ನಾನು {agent}, Marico ಪರವಾಗಿ ಡಿಜಿಟಲ್ ಸೇಲ್ಸ್ ಅಸಿಸ್ಟೆಂಟ್. ಇದು {shop} ಅಲ್ಲವೇ?",
    "Malayalam": "നമസ്കാരം! ഞാൻ {agent}, Marico-യുടെ ഡിജിറ്റൽ സെയിൽസ് അസിസ്റ്റന്റ് ആണ്. ഇത് {shop} ആണോ?",
    "Bengali": "নমস্কার! আমি {agent}, Marico-র পক্ষ থেকে ডিজিটাল সেলস অ্যাসিস্ট্যান্ট বলছি। এটা কি {shop}?",
    "Odia": "ନମସ୍କାର! ମୁଁ {agent}, Marico ତରଫରୁ ଡିଜିଟାଲ ସେଲ୍ସ ଆସିଷ୍ଟାଣ୍ଟ କହୁଛି। ଏହା କ'ଣ {shop}?",
    "Assamese": "নমস্কাৰ! মই {agent}, Marico-ৰ তৰফৰ পৰা ডিজিটেল ছেলছ এছিষ্টেণ্ট কৈছোঁ। এইটো {shop} নেকি?",
}
HOLDING_LINE = {
    "Hindi": {"roman": "Ek second ji, line thodi slow hai. Kya aap dobara bolenge?",
              "devanagari": "एक सेकंड जी, लाइन थोड़ी स्लो है। क्या आप दोबारा बोलेंगे?"},
    "English": "Sorry, one second please - could you repeat that?",
    "Tamil": "ஒரு நிமிடம், மீண்டும் சொல்ல முடியுமா?",
    "Marathi": "एक सेकंद, कृपया पुन्हा सांगाल का?",
    "Gujarati": "એક સેકન્ડ, કૃપા કરીને ફરી કહેશો?",
    "Telugu": "ఒక్క క్షణం, దయచేసి మళ్ళీ చెప్పగలరా?",
    "Kannada": "ಒಂದು ಕ್ಷಣ, ದಯವಿಟ್ಟು ಮತ್ತೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?",
    "Malayalam": "ഒരു നിമിഷം, ദയവായി ഒന്നുകൂടി പറയാമോ?",
    "Bengali": "এক সেকেন্ড, আবার একটু বলবেন?",
    "Odia": "ଗୋଟିଏ ମିନିଟ୍, ଦୟାକରି ପୁଣି କହିବେ କି?",
    "Assamese": "এক চেকেণ্ড, অনুগ্ৰহ কৰি আকৌ এবাৰ ক'বনে?",
}
CLOSING_LINE = {
    "Hindi": {"roman": "Dhanyavaad ji, aapka din shubh ho!", "devanagari": "धन्यवाद जी, आपका दिन शुभ हो!"},
    "English": "Thank you, have a good day!",
    "Tamil": "நன்றி, நல்ல நாள்!",
    "Marathi": "धन्यवाद, तुमचा दिवस छान जावो!",
    "Gujarati": "આભાર, તમારો દિવસ શુભ રહે!",
    "Telugu": "ధన్యవాదాలు, మీ రోజు శుభంగా ఉండాలి!",
    "Kannada": "ಧನ್ಯವಾದಗಳು, ನಿಮ್ಮ ದಿನ ಶುಭವಾಗಲಿ!",
    "Malayalam": "നന്ദി, നല്ലൊരു ദിവസം ആശംസിക്കുന്നു!",
    "Bengali": "ধন্যবাদ, আপনার দিন ভালো কাটুক!",
    "Odia": "ଧନ୍ୟବାଦ, ଆପଣଙ୍କ ଦିନ ଶୁଭ ହେଉ!",
    "Assamese": "ধন্যবাদ, আপোনাৰ দিনটো ভাল হওক!",
}
ORDER_DONE_LINE = {   # used only if the LLM fails after the order was placed
    "Hindi": {"roman": "Aapka order number {ref} confirm ho gaya hai ji, details WhatsApp par bhej di hain.",
              "devanagari": "आपका ऑर्डर नंबर {ref} कन्फ़र्म हो गया है जी, डिटेल्स WhatsApp पर भेज दी हैं।"},
    "English": "Your order number {ref} is confirmed; the details are on WhatsApp.",
    "Tamil": "உங்கள் ஆர்டர் எண் {ref} உறுதி செய்யப்பட்டது; விவரங்கள் WhatsApp-ல் அனுப்பப்பட்டன.",
}

CONFIRM_ASK_LINE = {  # used when a reply claimed an order that does not exist (see claims_order_placed)
    "Hindi": {"roman": "Ek baar pakka kar loon ji - kya main yeh order abhi place kar doon?",
              "devanagari": "एक बार पक्का कर लूँ जी - क्या मैं यह ऑर्डर अभी प्लेस कर दूँ?"},
    "English": "Just to be sure - shall I place this order now?",
    "Tamil": "உறுதி செய்ய - இந்த ஆர்டரை இப்போது போடலாமா?",
}
FILLER_LINE = {       # spoken by the voice console while the agent works (latency masking)
    "Hindi": {"roman": "Ji, ek second...", "devanagari": "जी, एक सेकंड..."},
    "English": "One moment please...", "Tamil": "ஒரு நிமிடம்...", "Marathi": "एक मिनिट हं...",
    "Gujarati": "એક મિનિટ...", "Telugu": "ఒక్క క్షణం...", "Kannada": "ಒಂದು ಕ್ಷಣ...", "Malayalam": "ഒരു നിമിഷം...",
    "Bengali": "এক মিনিট...", "Odia": "ଗୋଟିଏ ମିନିଟ୍...", "Assamese": "এক মিনিট...",
}
REPROMPT_LINE = {     # first silence: fixed line, no LLM call
    "Hindi": {"roman": "Hello ji, kya aap mujhe sun pa rahe hain?", "devanagari": "हैलो जी, क्या आप मुझे सुन पा रहे हैं?"},
    "English": "Hello, can you hear me?",
    "Tamil": "ஹலோ, நான் பேசுவது கேட்கிறதா?",
}
ASK_AGAIN_LINE = {    # used when a reply kept claiming an item was added that is not in the cart
    "Hindi": {"roman": "Ek baar dobara bata dijiye ji - kaunsa product aur kitne pieces jod doon?",
              "devanagari": "एक बार दोबारा बता दीजिए जी - कौन सा प्रोडक्ट और कितने पीस जोड़ दूँ?"},
    "English": "Could you tell me once more which product and how many pieces to add?",
    "Tamil": "எந்த பொருள், எத்தனை பீஸ் சேர்க்க வேண்டும் என்று மீண்டும் சொல்ல முடியுமா?",
}
COMPLAINT_LOGGED_LINE = {  # used when code logs a complaint the model did not
    "Hindi": {"roman": "Maaf kijiye ji, yeh galti hamari taraf se hui. Aapki shikayat darj kar li hai, number {ref}. "
                       "Distributor team ise jaldi theek karegi. Kya aaj ka order bhi le loon?",
              "devanagari": "माफ़ कीजिए जी, यह गलती हमारी तरफ़ से हुई। आपकी शिकायत दर्ज कर ली है, नंबर {ref}। "
                            "डिस्ट्रीब्यूटर टीम इसे जल्दी ठीक करेगी। क्या आज का ऑर्डर भी ले लूँ?"},
    "English": "I'm sorry about that. I have logged your complaint, number {ref}, and the distributor team will "
               "resolve it. Shall I take today's order as well?",
    "Tamil": "மன்னிக்கவும். உங்கள் புகார் பதிவு செய்யப்பட்டது, எண் {ref}. விநியோகஸ்தர் குழு விரைவில் சரி செய்யும். "
             "இன்றைய ஆர்டரையும் எடுக்கலாமா?",
}
NO_RESPONSE_END_LINE = {  # second consecutive silence: the call ends and a retry is scheduled
    "Hindi": {"roman": "Lagta hai abhi baat nahi ho pa rahi. Main thodi der baad call karta hoon. Dhanyavaad ji!",
              "devanagari": "लगता है अभी बात नहीं हो पा रही। मैं थोड़ी देर बाद कॉल करता हूँ। धन्यवाद जी!"},
    "English": "I can't hear you right now, so I'll call back a little later. Thank you!",
    "Tamil": "இப்போது கேட்க முடியவில்லை, சிறிது நேரத்தில் மீண்டும் அழைக்கிறேன். நன்றி!",
}

# Phrases stating that an order exists or giving an order number. Checked only while a cart is pending and
# no order exists, so a confirmed callback on an empty cart is not matched.
_ORDER = r"(order|ऑर्डर|ஆர்டர்)"
_DONE = (r"(placed|confirmed|confirm\w*\s+(ho\s+gay[ai]|kar\s+di(ya)?\b|ho\s+chuka)|place\w*\s+(ho\s+gay[ai]|kar\s+di(ya)?\b)"
         r"|book\w*\s+(ho\s+gay[ai]|kar\s+di(ya)?\b)|capture\w*\s+(ho\s+gay[ai]|kar\s+li(ya)?\b)"
         r"|(कन्फर्म|प्लेस|बुक)\s+(हो\s+गया|हो\s+गई|कर\s+दिया)|உறுதி\s*செய்யப்பட்டது|போடப்பட்டது)")
ORDER_CLAIM_PATTERNS = [
    rf"{_ORDER}\s*(number|no\.?|id|ref(erence)?|नंबर|எண்)",       # "order number 0001", "ऑर्डर नंबर"
    rf"{_ORDER}.{{0,40}}?{_DONE}",                                # "aapka order confirm ho gaya", "Order confirmed!"
    r"\b(has|have)\s+been\s+(placed|confirmed)\b",
    r"\b[A-Z]{2,5}-\d{4,}",                                       # an invented reference like "MO-20231120-001"
    # the plain "order ho gaya" and its equivalents in the call languages (at most one word in between)
    r"\border\s+(\w+\s+)?(ho\s+gay[ai]|ho\s+chuka|lag\s+gaya)\b",
    r"ऑर्डर\s+(\S+\s+)?(हो\s+गया|हो\s+गई|हो\s+चुका|लग\s+गया|झाली|झाला|झाले)",           # Hindi, Marathi
    r"অর্ডার\s+(\S+\s+)?(হয়ে\s+গেছে|হয়ে\s+গিয়েছে|নেওয়া\s+হয়েছে|কনফার্ম\s+হয়েছে)",  # Bengali
    r"ઓર્ડર\s+(\S+\s+)?(થઈ\s+ગયો|થઈ\s+ગયું|નોંધાઈ\s+ગયો|કન્ફર્મ\s+થઈ\s+ગયો)",          # Gujarati
    r"ఆర్డర్\s+(\S+\s+)?(అయింది|నమోదు\s+అయింది|కన్ఫర్మ్\s+అయింది)",                    # Telugu
    r"ಆರ್ಡರ್\s+(\S+\s+)?(ಆಗಿದೆ|ಕನ್ಫರ್ಮ್\s+ಆಗಿದೆ)",                                    # Kannada
    r"ഓർഡർ\s+(\S+\s+)?(ആയി|സ്ഥിരീകരിച്ചു|കൺഫേം\s+ചെയ്തു)",                            # Malayalam
    r"ଅର୍ଡର\s+(\S+\s+)?(ହୋଇଗଲା|ହୋଇଛି|କନଫର୍ମ\s+ହୋଇଛି)",                               # Odia
]


_NOT_YET = re.compile(r"\b(before|once|after|will|shall|can|could|should|would|to be|if|when|kya|agar|jab)\b",
                      re.IGNORECASE)
# right after the match: a negation ("order nahi hua", "ऑर्डर झाली नाही") or a past reference ("jo order ho gaya tha")
_NOT_DONE_AFTER = re.compile(r"^\s*(hai\s+)?(nahi|nahin|tha|thi|था|थी|नहीं|नाही|না|નથી|లేదు|ಇಲ್ಲ|ഇല്ല|ନାହିଁ|இல்லை)(?=\W|$)",
                             re.IGNORECASE)


# Problems with an earlier order or delivery, by complaint category (first match wins). "galat number"
# (wrong person) is excluded explicitly.
COMPLAINT_CUES = [
    ("wrong_quantity", r"\bsirf\s+[0-9०-९]+\s+(hi\s+)?(aaye|aaya|aayi|aai|mile|mila)\b|\bkam\s+(aaye|aaya|aayi|mile|mila)\b"
                       r"|\bonly\s+[0-9]+\s+(came|arrived)\b|\bwrong quantity\b|सिर्फ\s*[0-9०-९]+\s*(ही\s*)?(आए|आये|आया|मिले)"
                       r"|कम\s+(आए|आये|आया|मिले)"),
    ("wrong_product", r"\bgalat\s+(maal|product|saman|samaan|item|cheez)\b|\bwrong\s+(product|item)\b"
                      r"|गलत\s+(माल|सामान|प्रोडक्ट)"),
    ("damaged", r"\b(toot|tut|toota|tuta|tooti|tuti|phat|leak|leaking|damage|damaged|broken|kharab)\w*"
                r"|टूट|खराब|ख़राब|लीक"),
    ("quality", r"\bexpir\w*|एक्सपायर"),
    ("delivery_delay", r"\b(nahi|nahin)\s+(aaya|aaye|aayi|pahuncha|pahunche|mila|mile)\b|\bdidn'?t\s+arrive\b"
                       r"|\bdid not arrive\b|\b(der se|late)\s+(aaya|aaye|aayi|pahuncha|delivery)\b"
                       r"|नहीं\s+(आया|आए|आये|पहुंचा|पहुँचा|मिला)"),
    ("other", r"\b(complaint|shikayat)\b|शिकायत"),
]


REGIONAL_COMPLAINT_CUES = [   # Tamil | Marathi | Gujarati
    ("wrong_quantity", r"குறைவா(க|கத்)?\s*வந்த|कमी\s+आल|ઓછા\s+આવ્યા|ઓછું\s+આવ્યું"),
    ("wrong_product", r"தவறான\s*(பொருள்|சரக்கு)|चुकीचा\s+माल|चुकीचे\s+(सामान|प्रॉडक्ट)|ખોટો\s+માલ"),
    ("damaged", r"சேதம்|உடைந்த|फुटलेल|ખરાબ|તૂટેલ"),
    ("other", r"புகார்|तक्रार|ફરિયાદ"),
]


def complaint_category(text: str) -> str | None:
    """Category of a complaint about an earlier order in `text`, or None (scenario CS06)."""
    low = (text or "").lower()
    if re.search(r"galat\s+(number|no|dukaan|shop)|गलत\s+(नंबर|दुकान)|wrong\s+(number|shop)"
                 r"|samajh\s+(me\s+|mein\s+)?nahi\s+aa|समझ\s+(में\s+)?नहीं\s+आ", low):
        return None                         # wrong person, or "I didn't understand"
    for category, pattern in COMPLAINT_CUES + REGIONAL_COMPLAINT_CUES:
        if re.search(pattern, low):
            return category
    return None


# "Yes / speaking" in the languages of the data (identity confirmation)
AFFIRMATIVE_LATIN = re.compile(r"\b(haan|haa|han|ha|haanji|hanji|ji|jee|yes|yeah|yep|bilkul|boliye|bolo|bolie|"
                               r"speaking|main\s+hi|hum\s+hi|aama|aamam|houdu|avunu|athe|hoy|ho)\b", re.IGNORECASE)
AFFIRMATIVE_NATIVE = ("हाँ", "हां", "जी", "बोलिए", "बोलो", "मैं ही", "हम ही", "हो", "होय", "ஆமாம்", "ஆம்", "சொல்லுங்க",
                      "நான் தான்", "હા", "હું જ", "అవును", "నేనే", "ಹೌದು", "ನಾನೇ", "അതെ", "ഞാൻ തന്നെ", "হ্যাঁ",
                      "আমিই", "ହଁ", "ମୁଁ", "হয়", "মইয়েই")


def confirms_identity(text: str, shop_name: str) -> bool:
    """True if the person on the line said yes (or named the shop) without denying it."""
    text = text or ""
    denied = re.search(r"\b(nahi|nahin|no|not|galat|wrong)\b|नहीं|गलत|இல்லை|ના\b|नाही", text.lower())
    strong_yes = re.search(r"\b(haan|haanji|hanji|yes|bilkul)\b|हाँ|हां|ஆமாம்|હા", text, re.IGNORECASE)
    if denied and not strong_yes:
        return False                                  # "nahi ji, galat number" is not a yes
    if AFFIRMATIVE_LATIN.search(text) or any(w in text for w in AFFIRMATIVE_NATIVE):
        return True
    first = (shop_name or "").split()[0].lower() if shop_name else ""
    return bool(first and first in text.lower())


def claims_order_placed(text: str) -> bool:
    """Return True if the text states that an order exists ("order confirmed", "order number 0001").

    Future or conditional phrasing ("once your order is confirmed", "kya order confirm kar doon") is ignored.
    """
    text = text or ""
    for p in ORDER_CLAIM_PATTERNS:
        for m in re.finditer(p, text, flags=re.IGNORECASE):
            context = text[max(0, m.start() - 20):m.end()]
            end = re.search(r"[.!?।\n]", text[m.end():])
            if (_NOT_YET.search(context) or _NOT_DONE_AFTER.search(text[m.end():])
                    or (end and end.group() == "?")):          # a question ("order ho gaya?") claims nothing
                continue
            return True
    return False


# BCP-47 locales for browser speech recognition / synthesis (and Whisper language hints)
LOCALES = {"Hindi": "hi-IN", "English": "en-IN", "Tamil": "ta-IN", "Telugu": "te-IN", "Kannada": "kn-IN",
           "Malayalam": "ml-IN", "Marathi": "mr-IN", "Gujarati": "gu-IN", "Bengali": "bn-IN", "Odia": "or-IN",
           "Assamese": "as-IN"}
WHISPER_CODES = {"Hindi": "hi", "English": "en", "Tamil": "ta", "Telugu": "te", "Kannada": "kn", "Malayalam": "ml",
                 "Marathi": "mr", "Gujarati": "gu", "Bengali": "bn", "Odia": "or", "Assamese": "as"}
LANGUAGES = list(LOCALES)


# First-person verb forms that change with the speaker's gender. Only forms with "hoon/हूँ" (I am ...) and the
# first-person future ("karungi/करूँगी") are touched, so they always refer to the agent itself. Applied to fixed
# lines and to every model reply, because models slip ("भेज रहा हूँ" from a female persona).
_HOON = r"(?=\s+(?:हूँ|हूं))"
_HOON_LATIN = r"(?=\s+(?:hoon|hun|hu|hoo)\b)"
_END = r"(?=[\s।,.?!]|$)"
_TO_FEMALE = [
    (r"(रह|गय|चुक|त)ा" + _HOON, lambda m: {"गय": "गई"}.get(m.group(1), m.group(1) + "ी")),
    (r"([ूऊ][ँं]?ग)ा" + _END, r"\1ी"),                                   # करूँगा -> करूँगी
    (r"\b(rah|gay|chuk|\w+?t)a" + _HOON_LATIN, r"\1i"),                   # raha / karta hoon
    (r"\b(\w+?)(u|oo)nga\b", r"\1\2ngi"),                                 # karunga -> karungi
    ("बोलतोय", "बोलतेय"),                                                  # Marathi greeting
]
_TO_MALE = [
    (r"(रह|चुक|त)ी" + _HOON, r"\1ा"), (r"ग(ई|यी)" + _HOON, "गया"),
    (r"([ूऊ][ँं]?ग)ी" + _END, r"\1ा"),
    (r"\b(rah|gay|chuk|\w+?t)i" + _HOON_LATIN, r"\1a"),
    (r"\b(\w+?)(u|oo)ngi\b", r"\1\2nga"),
    ("बोलतेय", "बोलतोय"),
]


def gendered(text: str, gender: str) -> str:
    """Make the agent's own first-person verbs match the persona's gender ("bol rahi hoon" for a woman)."""
    if not text:
        return text
    for pattern, repl in (_TO_FEMALE if (gender or "").lower() == "female" else _TO_MALE):
        text = re.sub(pattern, repl, text)
    return text


# Feminine verb forms used for the retailer ("kya aap ... sakti hain?"): the retailer is addressed with the
# respectful plural, which is masculine in form. Only sentences that contain "aap/आप" are changed.
_ADDRESS = [
    (r"(सक|रह|ले|कर|दे|चाह|बेच|मंगा|मँगा)ती(?=\s+हैं)", r"\1ते"), (r"(सक|रह)ी(?=\s+हैं)", r"\1े"),
    (r"(\S+)ेंगी" + _END, r"\1ेंगे"),
    (r"\b(sak|rah|le|kar|de|chah)ti(?=\s+hain\b)", r"\1te"), (r"\b(sak|rah)i(?=\s+hain\b)", r"\1e"),
    (r"\b(\w+)engi\b", r"\1enge"),
]


def polite_address(text: str) -> str:
    """Address the retailer with the respectful plural ("aap le sakte hain"), never with feminine forms."""
    out = []
    for sentence in re.split(r"(?<=[.?!।])\s+", text or ""):
        if re.search(r"आप|\baap\b", sentence, re.IGNORECASE):
            for pattern, repl in _ADDRESS:
                sentence = re.sub(pattern, repl, sentence)
        out.append(sentence)
    return " ".join(out)


def one_question(text: str) -> str:
    """Keep only the last question in a reply: the retailer can answer one question per turn."""
    sentences = re.split(r"(?<=[.?!।])\s+", (text or "").strip())
    questions = [i for i, x in enumerate(sentences) if x.rstrip().endswith(("?", "？"))]
    if len(questions) < 2:
        return text
    return " ".join(x for i, x in enumerate(sentences) if i not in questions[:-1])


def line(table: dict, language: str, script: str = "roman", **fmt) -> str:
    """Return a fixed line in `language`. Hindi entries may have "roman" and "devanagari" variants."""
    text = table.get(language) or table["English"]
    if isinstance(text, dict):
        text = text.get(script) or text["roman"]
    return text.format(**fmt) if fmt else text


def greeting(language: str, hindi_script: str, **fmt) -> str | None:
    template = GREETINGS.get(language)
    if isinstance(template, dict):
        template = template.get(hindi_script, template["roman"])
    return template.format(**fmt) if template else None


# ----------------------------------------------------------------------------- detection
_SCRIPT_RANGES = [  # (start, end, script)
    (0x0900, 0x097F, "devanagari"), (0x0980, 0x09FF, "bengali"), (0x0A80, 0x0AFF, "gujarati"),
    (0x0B00, 0x0B7F, "odia"), (0x0B80, 0x0BFF, "tamil"), (0x0C00, 0x0C7F, "telugu"),
    (0x0C80, 0x0CFF, "kannada"), (0x0D00, 0x0D7F, "malayalam"),
]
_SCRIPT_TO_LANGUAGE = {"gujarati": "Gujarati", "odia": "Odia", "tamil": "Tamil", "telugu": "Telugu",
                       "kannada": "Kannada", "malayalam": "Malayalam"}

# explicit requests: "English mein", "in English", "speak Hindi", "Tamil-la pesunga"
_REQUEST_WORDS = {"English": ("english", "angrezi", "angreji", "ingrezi"), "Hindi": ("hindi",),
                  "Tamil": ("tamil",), "Telugu": ("telugu",), "Kannada": ("kannada",), "Malayalam": ("malayalam",),
                  "Marathi": ("marathi",), "Gujarati": ("gujarati",), "Bengali": ("bengali", "bangla"),
                  "Odia": ("odia", "oriya"), "Assamese": ("assamese",)}
_REQUEST_CUES = re.compile(r"\b(in|mein|me|mai|main|speak|talk|baat|bolo|boliye|continue|language|bhasha|la|lo)\b")
# Chrome's hi-IN recogniser often writes English words in Devanagari ("इंग्लिश में बात करो")
_NATIVE_REQUEST_WORDS = {"English": ("इंग्लिश", "अंग्रेजी", "अंग्रेज़ी", "इंगलिश"), "Hindi": ("हिंदी", "हिन्दी")}
_NATIVE_CUES = ("में", "मे ", "बात", "बोल")

# Function words only (product/commerce words like order, stock, pieces are used in Hinglish too)
_ENGLISH = {"the", "is", "are", "please", "can", "could", "would", "we", "i", "you", "want", "need", "send",
            "yes", "okay", "ok", "that", "that's", "thats", "all", "how", "much", "what", "will", "my", "your",
            "it", "this", "don't", "dont", "have", "has", "give", "me", "thanks", "thank", "sure", "let's", "lets",
            "of", "for", "and", "but", "not", "any", "anything", "else", "just", "right", "now", "today", "also",
            "with", "be", "am", "was", "were", "there", "here", "go", "ahead", "fine", "good", "nothing"}
_HINGLISH = {"hai", "haan", "han", "nahi", "nahin", "nai", "ji", "kar", "karo", "kardo", "bhej", "bhejo", "bhejna",
             "ke", "ka", "ki", "mein", "hoon", "hu", "theek", "thik", "kitna", "kitne", "aur", "bhi", "wala", "wali",
             "dijiye", "chahiye", "rehne", "abhi", "kal", "baje", "kya", "mat", "accha", "achha", "acha", "hain",
             "se", "toh", "liya", "dena", "batao", "boliye", "bolo", "kijiye", "haa", "nako", "pahije", "dyaa"}


def _script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        for start, end, script in _SCRIPT_RANGES:
            if start <= cp <= end:
                counts[script] = counts.get(script, 0) + 1
                break
        else:
            if ch.isascii() and ch.isalpha():
                counts["latin"] = counts.get("latin", 0) + 1
    return counts


def detect_switch(text: str, current: str, home: str) -> str | None:
    """Return the language to switch to, or None when there is no clear signal.

    `current` is the session language; `home` is the retailer's preferred language from the master data.
    """
    clean = re.sub(r"\[[^\]]*\]", " ", text or "").strip()        # drop tags like [low confidence]
    if not clean:
        return None
    low = clean.lower()

    # 1. explicit request, e.g. "English mein baat karo", "can we continue in English"
    for lang, words in _REQUEST_WORDS.items():
        if any(re.search(rf"\b{w}\b", low) for w in words) and _REQUEST_CUES.search(low):
            return lang if lang != current else None
    for lang, words in _NATIVE_REQUEST_WORDS.items():
        if any(w in clean for w in words) and any(c in clean for c in _NATIVE_CUES):
            return lang if lang != current else None

    # 2. a different Indian script
    counts = _script_counts(clean)
    indic = {k: v for k, v in counts.items() if k != "latin"}
    if indic and sum(indic.values()) >= counts.get("latin", 0):
        script = max(indic, key=indic.get)
        if script == "devanagari":
            lang = home if home in ("Marathi", "Hindi") else "Hindi"
        elif script == "bengali":
            lang = home if home in ("Bengali", "Assamese") else "Bengali"
        else:
            lang = _SCRIPT_TO_LANGUAGE[script]
        return lang if lang != current else None

    # 3. Latin script: full English sentence vs. romanised Hindi
    tokens = re.findall(r"[a-z']+", low)
    eng = sum(t in _ENGLISH for t in tokens)
    hing = sum(t in _HINGLISH for t in tokens)
    if current != "English" and len(tokens) >= 4 and eng >= 3 and hing == 0:
        return "English"
    if current == "English" and home == "Hindi" and hing >= 2 and eng == 0:
        return "Hindi"
    return None
