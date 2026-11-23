"""Category taxonomy, keyword rules that map store categories onto it, and scope rules.

Every product gets a top-level `category` (e.g. "pc_components") and, when known, a
`subcategory` (e.g. "gpu"). The keyword rules below run first; products no rule
matches are classified by the LLM in batches (scrapers/llm_extract.py).

The scope rules decide what is "IT and electronics": store sections such as furniture,
kitchen or cosmetics are skipped before their pages are even downloaded, and off-topic
products that still get through are marked "out_of_scope" (hidden from search).

Pipeline position: scrape -> [catalog] -> search -> agent. Used by scrapers/discover.py
(URL scope) and scrapers/pipeline.py (category mapping, product scope).
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

# ===== Taxonomy =====
# Top-level category -> its subcategories. The first nine come from the project spec; the
# five after them were added on 2026-11-21 for big in-scope groups that sat in "other"
# (see docs/coverage.md).
TAXONOMY: dict[str, list[str]] = {
    "pc_components": ["cpu", "gpu", "motherboard", "ram", "storage", "psu", "case", "cooling"],
    "computers": ["laptop", "desktop", "mini_pc", "laptop_accessory"],
    "peripherals": ["monitor", "keyboard", "mouse", "headset", "webcam"],
    "networking": ["router", "switch", "access_point", "network_card"],
    "cables_and_adapters": ["hdmi", "displayport", "usb", "ethernet", "power_cable", "adapter"],
    "dev_boards": ["arduino", "raspberry_pi", "esp32", "stm32", "shields_and_modules"],
    "electronic_components": [
        "transistor",
        "resistor",
        "capacitor",
        "diode",
        "ic",
        "sensor",
        "relay",
        "connector",
    ],
    "power": ["power_module", "battery", "charger", "ups"],
    "tools": ["soldering", "multimeter", "breadboard", "jumper_wires"],
    "phones_and_accessories": [
        "smartphone",
        "tablet",
        "wearable",
        "phone_case",
        "screen_protector",
        "phone_holder",
    ],
    "printers_and_ink": ["printer", "ink_and_toner", "scanner"],
    "gaming": ["console", "game", "controller", "gaming_furniture", "vr_headset"],
    "audio_and_video": ["speaker", "microphone", "tv", "projector"],
    "cameras_and_security": ["security_camera", "video_recorder", "intercom", "camera"],
    # In scope (sold by a tech store) but not classified yet: the keyword rules found
    # nothing and no LLM has looked at it. Search still shows these products.
    "other": [],
    # Clearly not tech (lighting, wall sockets, keychains, home appliances): kept in the
    # catalog so a rule change can bring them back, but hidden from search and left out
    # of the coverage statistics.
    "out_of_scope": [],
}
CATEGORY_KEYS = list(TAXONOMY)
SUBCATEGORY_KEYS = [sub for subs in TAXONOMY.values() for sub in subs]
OUT_OF_SCOPE_CATEGORY = "out_of_scope"

# Prefix for rules that must not fire on cables: "USB microphone" is a microphone, but
# "microphone cable" is a cable. (?!...) is a negative lookahead: the rule matches only
# if the word "cable" appears nowhere in the text.
_NOT_A_CABLE = r"^(?!.*(?:\bcables?\b|კაბელ))(?=.*(?:"
_END = r"))"

# ===== Keyword rules =====
# (regex, category, subcategory), tried top to bottom; the first match wins, so the order
# matters. Patterns cover English and Georgian; Georgian ones are word stems (no \b),
# because Georgian words take endings (ლეპტოპი, ლეპტოპის, ლეპტოპები).
_RULES: list[tuple[str, str, str | None]] = [
    # --- Clearly off-topic first, for stores whose only clue is the product name ---
    (
        (
            r"chandelier|ლუსტრ|\bsconces?\b|floodlight|\blamps?\b|ნათურ|wall switch|"
            r"power socket|faceplate|circuit breaker|distribution (?:board|panel)|junction box|"
            r"keychain|key ring|ბრელოკ|\bwallets?\b|საფულ|\bstickers?\b|სტიკერ|sunglasses|"
            r"air purifier|\bkettle|hair ?dryer|toothbrush|\bumbrella|exhaust fan|"
            r"ventilation fan"
        ),
        "out_of_scope",
        None,
    ),
    # --- Power: "laptop charger" is a charger, not a laptop ---
    (
        r"\bchargers?\b|დამტენ|wireless charg|charging (?:station|dock|stand|pad)",
        "power",
        "charger",
    ),
    (
        r"\bbatter(?:y|ies)\b|ბატარე|აკუმულატორ|power ?bank|პაუერ ?ბანკ|\b18650\b|li-?ion|\blipo\b",
        "power",
        "battery",
    ),
    (r"\bups\b|uninterruptible|უწყვეტი კვების", "power", "ups"),
    (r"power station|portable power|\binverter\b|ინვერტორ", "power", "power_module"),
    (
        (
            r"power module|\bbuck\b|boost converter|step[- ]?(?:down|up)|dc[-/]dc|ac[-/]dc|led driver|"
            r"led power supply|switching power supply|კვების მოდულ"
        ),
        "power",
        "power_module",
    ),
    # --- Tools ---
    (r"solder|შედუღ|hot air station|\bflux\b|\brosin\b|კანიფოლ", "tools", "soldering"),
    (
        r"heat ?shrink|თერმოსაჭიმ|თერმოკემბრიკ|drill bit|tweezers|screwdriver|insulat\w* tape|crocodile|\bglue\b",
        "tools",
        None,
    ),
    (
        r"multimeter|მულტიმეტრ|\btester\b|ტესტერ|oscilloscope|voltmeter|ammeter|tachometer|caliper",
        "tools",
        "multimeter",
    ),
    (r"breadboard|მაკეტის დაფ|პურის დაფ", "tools", "breadboard"),
    (r"jumper|dupont|ჯამპერ", "tools", "jumper_wires"),
    # --- Development boards ---
    (r"arduino|არდუინო", "dev_boards", "arduino"),
    (r"raspberry|\brpi\b", "dev_boards", "raspberry_pi"),
    (r"\besp[-\s]?32|\besp[-\s]?8266|nodemcu|\bwemos\b", "dev_boards", "esp32"),
    (r"\bstm32|blue ?pill", "dev_boards", "stm32"),
    # Arduino-compatible boards sold without the brand name ("AR001 UNO R3 CH340").
    (r"\buno r[34]\b|\bnano v3|\bmega ?2560|\bpro mini\b|\bleonardo\b", "dev_boards", "arduino"),
    (r"development board|dev board|ინტელექტუალური ბარათ", "dev_boards", None),
    (r"\bshields?\b|breakout|expansion board", "dev_boards", "shields_and_modules"),
    # USB-to-serial programmers (CP2102, CH340) are what flashes a board: dev-board kit.
    (r"programmer|პროგრამატორ|usb to ttl", "dev_boards", "shields_and_modules"),
    # --- Electronic components ---
    (r"sensor|სენსორ|датчик", "electronic_components", "sensor"),
    (r"transistor|ტრანზისტ|\bmosfet\b|\bigbt\b", "electronic_components", "transistor"),
    (r"resistor|რეზისტ|potentiometer|პოტენციომეტ|trimpot", "electronic_components", "resistor"),
    (r"capacitor|კონდენსატ", "electronic_components", "capacitor"),
    (r"\bdiodes?\b|photodiode|დიოდ|zener|rectifier", "electronic_components", "diode"),
    (
        (
            r"\bics?\b|integrated circuit|microchip|მიკროსქემ|\bop-?amp\b|\beeprom\b|"
            r"voltage regulator|microcontroller|მიკროკონტროლ"
        ),
        "electronic_components",
        "ic",
    ),
    (r"\brelays?\b|რელე", "electronic_components", "relay"),
    # Connectors and sockets, before peripherals: "PS2 mouse interface socket" is a part.
    # შემაერთებელი / შტეკერი = connector / plug (edisonstore.ge's section names). Never for
    # cables: "შემაერთებელი კაბელი" is a connecting cable. Plain "socket" isn't enough
    # either: an LGA1700 motherboard socket is a motherboard.
    (
        _NOT_A_CABLE
        + (
            r"connector|კონექტორ|შემაერთებ|შტეკერ|terminal block|pin header|"
            r"(?:interface|ic|dip|pin|test) sockets?"
        )
        + _END,
        "electronic_components",
        "connector",
    ),
    (r"optocoupler|optoisolator|ოპტრონ", "electronic_components", None),
    # More component types sold by dac.ge (names start with the part type).
    (
        (
            r"\bfuses?\b|\bcrystal \d|quartz|oscillator|\btriac\b|thyristor|varistor|"
            r"inductor|\bchoke\b|buzzer|reed switch|\bdip \d|^switch \d|heatsink|\bknob\b|"
            r"thermostat|\bოპტრონ|დროსელ"
        ),
        "electronic_components",
        None,
    ),
    # Project boxes for finished circuits ("Enclosure plastic Z40 75-100-175").
    (r"\benclosure|project box", "electronic_components", None),
    # Buttons and switches are components, but the spec has no subcategory for them.
    (
        (
            r"push-?button|tact switch|toggle switch|rocker switch|micro ?switch|ღილაკ|ჩამრთველ|"
            r"გადამრთველ"
        ),
        "electronic_components",
        None,
    ),
    # --- Webcams before the camera rules below ---
    (r"webcam|web ?camera|ვებ ?კამერ", "peripherals", "webcam"),
    # --- Laptop bags and stands before the laptop rule ("laptop backpack" isn't a laptop) ---
    (
        (
            r"(?:laptop|notebook|macbook)\b.{0,40}\b(?:bags?|cases?|sleeves?|stands?|backpacks?|"
            r"covers?)\b|(?:laptop|notebook)[ -]?accessor|cooling pad|(?:laptop|notebook) cooler|"
            r"\bcaddy\b|briefcase|handbag|"
            r"\bbackpacks?\b|"
            r"\bsleeves?\b|\bbags?\b|ჩანთ|"
            # Georgian "a laptop's ..." / "for a laptop" (ლეპტოპის, ლეპტოპისთვის) name an
            # accessory, as does სადგამი (stand); the laptop itself is ლეპტოპი.
            r"ლეპტოპის|ნოუთბუქის|სადგამ"
        ),
        "computers",
        "laptop_accessory",
    ),
    # --- Phone accessories before cameras and cables ("lens protector for iPhone") ---
    (
        r"(?:mobile|phone|tablet|smart ?watch|e-?book|ipad)[ -]?accessor|მობილურის აქსესუარ",
        "phones_and_accessories",
        None,
    ),
    (
        (
            r"screen protector|tempered glass|safety glass|protective (?:glass|film)|hydrogel|"
            r"lens protector|ეკრანის დამცავ|დამცავი მინ|დამცავები"
        ),
        "phones_and_accessories",
        "screen_protector",
    ),
    # --- GPU holders and anti-sag supports are case accessories, not graphics cards ---
    (
        (
            r"(?:graphics card|video card|gpu|vga) (?:holder|support|bracket|stand)|anti.?sag|"
            r"ვიდეობარათის (?:საყრდენ|სადგამ)"
        ),
        "pc_components",
        "case",
    ),
    # --- PC cases and their coolers before phone cases: the Georgian stem ქეის ("case")
    # also names a PC case ("კომპიუტერის ქეისი") and case coolers ("ქეისის ქულერები") ---
    (r"ქეისის (?:ქულერ|ვენტილატორ)|case fans?\b", "pc_components", "cooling"),
    (r"კომპიუტერის ქეის|pc case|computer case|tower case|\batx case", "pc_components", "case"),
    (
        (
            r"\bcases?\b.{0,40}\b(?:iphone|ipad|galaxy|redmi|xiaomi|pixel|phone|airpods|"
            r"realme|poco|honor|huawei|oneplus|samsung|nokia|motorola|oppo|vivo|tecno|infinix)|"
            r"(?:iphone|ipad|galaxy|phone|tablet|magsafe)\b.{0,40}\bcases?\b|carrying cases?|"
            r"\bbumper\b|ქეის|ჩეხოლ|\bcovers?\b|flip ?cover|\bfolio\b"
        ),
        "phones_and_accessories",
        "phone_case",
    ),
    (
        (
            r"phone (?:holder|stand|mount)|car (?:holder|mount|cradle)|\bcradles?\b|"
            r"magnetic holder|selfie stick|დამჭერ"
        ),
        "phones_and_accessories",
        "phone_holder",
    ),
    # --- Cameras and security ---
    (r"\bnvr\b|\bdvr\b|video recorder|ჩამწერ", "cameras_and_security", "video_recorder"),
    (
        (
            r"ip ?camera|cctv|security camera|surveillance|bullet camera|dome camera|"
            r"baby monitor|სათვალთვალ|სამეთვალყურეო"
        ),
        "cameras_and_security",
        "security_camera",
    ),
    (
        r"intercom|დომოფონ|door ?bell|კარის ზარ|access control",
        "cameras_and_security",
        "intercom",
    ),
    (
        (
            r"dash ?cam|action cam|\bgopro\b|insta360|\bdslr\b|mirrorless|camcorder|camera|"
            r"კამერ|ფოტოაპარატ"
        ),
        "cameras_and_security",
        "camera",
    ),
    # --- Networking before cables, so "WiFi adapter" is a network card ---
    (
        (
            r"network (?:card|adapter)|wi-?fi adapter|wireless adapter|\bnic\b|ქსელური ბარათ|"
            r"bluetooth adapter"
        ),
        "networking",
        "network_card",
    ),
    # SFP modules plug fibre or copper into a switch: a network interface, like a NIC.
    (r"\bsfp\+?(?:\b|\d)|transceiver", "networking", "network_card"),
    # Server and network racks/cabinets (Georgian: რეკი, რეკები).
    (r"\bracks?\b|network cabinet|server cabinet|\bრეკ(?:ი|ები|ის)\b", "networking", None),
    (
        r"access point|\bmesh\b|range extender|repeater|wi-?fi extender",
        "networking",
        "access_point",
    ),
    (r"router|როუტერ|მარშრუტიზატორ|\bmodem\b|მოდემ", "networking", "router"),
    (
        (
            r"network switch|ethernet switch|desktop switch|gigabit switch|\bpoe switch|"
            r"\d+[- ]port switch|კომუტატორ"
        ),
        "networking",
        "switch",
    ),
    # --- Computers before PC components: laptop names list their CPU, RAM and SSD.
    # Also before tablets: pcshop.ge files laptops under "Ultraslim and Tablet Notebooks".
    # Software licences: in scope, but no category fits; explicit "other" keeps them out of
    # the laptop rule ("OEM Windows 11 Pro" sits in pcshop.ge's notebook section).
    (
        (
            r"\bwindows 1[01]\b|microsoft office|office 20\d\d|antivirus|kaspersky|\beset\b|"
            r"license key|ლიცენზი"
        ),
        "other",
        None,
    ),
    # Laptop RAM: "Notebook Memory" sections and SODIMM modules are RAM.
    (r"(?:notebook|laptop) memory|\bso-?dimm\b", "pc_components", "ram"),
    # Not for peripherals and parts that carry a laptop series name ("Lenovo Legion H600
    # headset", "CPU fan for HP Probook"): the lookahead skips texts that mention them ---
    (
        r"^(?!.*(?:monitor|მონიტორ|headset|headphone|\bmouse\b|keyboard|მაუს|კლავიატურ|"
        r"ყურსასმენ|\bfan\b|surge|\bpen\b))(?=.*(?:"
        + (
            r"laptop|notebook|ლეპტოპ|ნოუთბუქ|macbook|chromebook|ultrabook|ideapad|thinkpad|"
            r"vivobook|zenbook|inspiron|latitude|pavilion|elitebook|probook|expertbook|"
            r"\blegion\b|victus"
        )
        + _END,
        "computers",
        "laptop",
    ),
    (r"mini ?pc|\bnuc\b|მინი კომპიუტერ|beelink|minisforum", "computers", "mini_pc"),
    (
        (
            # Georgian "კომპიუტერი/-ები" (a computer, computers) but not the genitive
            # "კომპიუტერის" ("a gaming computer's mouse" is a mouse).
            r"desktop pc|desktop computer|gaming pc|all-in-one|სისტემური ბლოკ|\bimac\b|"
            r"სათამაშო კომპიუტერ(?:ი|ები)?\b|პერსონალური კომპიუტერ(?:ი|ები)?\b|დესკტოპ|"
            # All-in-one PCs written with spaces ("HP 205 G4 22 All in One PC"; not an
            # "All in one" microphone), "AIO PC" (not an AIO liquid CPU cooler), and the
            # Georgian names: მონობლოკი (monoblock), AIO / office / gaming computer.
            r"\ball in one (?:pc|computer)|\baio (?:pc|computer)|მონობლოკ|"
            r"aio კომპიუტერ(?:ი|ები)?\b|საოფისე კომპიუტერ(?:ი|ები)?\b|გეიმინგ კომპიუტერ(?:ი|ები)?\b|"
            # A store's section of complete computers ("Computers > PCShop Desktops"):
            # only the plural, so a "desktop microphone" stays a microphone.
            r"\bdesktops\b"
        ),
        "computers",
        "desktop",
    ),
    # --- A processor and a laptop screen size in one title is a laptop ("ASUS TUF Gaming
    # 15.6 AMD Ryzen 7 ... RTX 4050 16/512GB": TUF is also a graphics card line) ---
    (
        (
            r"^(?=.*(?:core\s?(?:i\d|ultra)|\bi[3579]-\d{4,5}|ryzen))"
            r"(?=.*\b1[1-8]\.\d\b(?!\s*(?:ghz|mm|cm|v|a|w)\b))"
        ),
        "computers",
        "laptop",
    ),
    # --- A processor and a graphics chip in one title is a whole PC ("I5-10400F RAM 16GB
    # SSD 2TB RTX 3080", "AMD Ryzen 5 5500 RTX 3060TI 8GB"): a part's listing never names
    # both. "RX Vega" (a processor's built-in graphics) has no model number ---
    (
        (
            r"^(?=.*(?:core\s?(?:i\d|ultra)|\bi[3579]-\d{4,5}|ryzen\s?[3579]|xeon))"
            r"(?=.*\b(?:rtx|gtx|rx)\s?-?\d{3,4})"
        ),
        "computers",
        "desktop",
    ),
    # --- A complete computer described by its parts: a processor AND memory AND a disk
    # size ("Vector 3 Intel Core i3-14100 H610M RAM 8GB SSD 256GB", "AMD Ryzen 5 2400G |
    # 8GB DDR4 | HDD 500GB"). Before the CPU and GPU rules, so the chip name in such a
    # title ("RTX 5050", "Athlon 3050U") can't file the computer as a part. A processor
    # or motherboard listing doesn't state a disk size ---
    (
        (
            r"^(?!.*\bfor (?:amd|intel|ryzen|core)\b)"  # "SSD for Ryzen builds": a part
            r"(?=.*(?:core\s?(?:i\d|ultra)|\bi[3579]-\d{4,5}|ryzen|athlon|celeron|pentium|xeon))"
            r"(?=.*(?:\bram\b|\bddr\d))"
            r"(?=.*(?:(?:ssd|hdd|nvme)\s*\d+\s?(?:gb|tb)|\d+\s?(?:gb|tb)\s*(?:ssd|hdd|nvme)))"
        ),
        "computers",
        "desktop",
    ),
    # --- Wearables before peripherals: a watch's "heart rate monitor" isn't a monitor ---
    (
        (
            r"smart ?watch|სმარტ საათ|apple watch|galaxy watch|redmi watch|\bamazfit\b|"
            r"\bwatch \d|\bband \d|fitness (?:band|tracker)|smart (?:band|ring|glasses)|"
            r"სმარტ ბეჭედ|watch (?:strap|band)"
        ),
        "phones_and_accessories",
        "wearable",
    ),
    # --- Peripherals before cables: "USB keyboard" is a keyboard ---
    (
        r"graphics? tablet|drawing tablet|pen tablet|გრაფიკული პლანშეტ|\bwacom\b|stylus|სტილუს",
        "peripherals",
        None,
    ),
    (r"monitor|მონიტორ", "peripherals", "monitor"),
    (r"keyboard|კლავიატურ", "peripherals", "keyboard"),
    (r"mouse ?pads?|mousepad|desk ?mat|მაუსპად", "peripherals", None),
    (r"\bmouse\b|\bmice\b|მაუს|თაგვ", "peripherals", "mouse"),
    (
        r"headset|headphone|earphone|earbud|\bbuds\b|ყურსასმენ|airpods",
        "peripherals",
        "headset",
    ),
    # --- Gaming, printers and audio: before cables, but never for a cable ---
    (
        _NOT_A_CABLE
        + (
            r"\bgames?\b.{0,30}\b(?:ps[45]|playstation|xbox|nintendo|switch)|"
            r"\b(?:ps[45]|playstation|xbox|nintendo switch)\b.{0,30}\bgames?\b"
        )
        + _END,
        "gaming",
        "game",
    ),
    (
        _NOT_A_CABLE
        + (
            r"gamepad|game ?pad|game ?controller|wireless controller|dualsense|dualshock|"
            r"joy-?con|joysticks?|ჯოისტიკ|racing wheel|steering wheel|\bbackbone one\b"
        )
        + _END,
        "gaming",
        "controller",
    ),
    (
        r"gaming (?:chair|desk|table|მაგიდა|სკამ)|სათამაშო სავარძ|სავარძელ",
        "gaming",
        "gaming_furniture",
    ),
    (r"\bvr\b|virtual reality|meta quest|oculus|vision pro", "gaming", "vr_headset"),
    (
        _NOT_A_CABLE
        + (
            r"playstation|\bps[45]\b|\bxbox\b|nintendo|steam deck|rog ally|legion go|"
            r"კონსოლ|game console|switch (?:oled|lite|2)\b"
        )
        + _END,
        "gaming",
        "console",
    ),
    (r"gaming[ -]accessor", "gaming", None),
    # "Ink Printers" is a printer section, so "ink" counts only when no "printer" follows.
    (
        _NOT_A_CABLE + r"cartridge|toner|კარტრიჯ|ტონერ|მელან|\binks?\b(?!.*printer)" + _END,
        "printers_and_ink",
        "ink_and_toner",
    ),
    (
        _NOT_A_CABLE + r"printer|პრინტერ|\bmfp\b|plotter|laserjet|deskjet|ecotank|pixma" + _END,
        "printers_and_ink",
        "printer",
    ),
    (_NOT_A_CABLE + r"scanner|სკანერ" + _END, "printers_and_ink", "scanner"),
    (_NOT_A_CABLE + r"projector|პროექტორ" + _END, "audio_and_video", "projector"),
    (
        _NOT_A_CABLE
        + (
            r"\bspeakers?\b|დინამიკ|soundbar|sound ?bar|subwoofer|acoustic|acustic|აკუსტიკ|"
            r"boombox|partybox|home theat|audio[ -]system"
        )
        + _END,
        "audio_and_video",
        "speaker",
    ),
    (
        _NOT_A_CABLE + r"microphone|მიკროფონ|\bmics?\b|lavalier" + _END,
        "audio_and_video",
        "microphone",
    ),
    # --- Phones and tablets: before PC parts ("8GB RAM" in a phone name), never cables ---
    (
        _NOT_A_CABLE
        + (
            # \bpad\s?(?:\d|pro|se): Redmi Pad 2, Xiaomi Pad 7 Pro (mouse pads matched earlier)
            r"\btablets?\b|პლანშეტ|\bipad\b|galaxy tab|\bpad\s?(?:\d|pro\b|se\b)|e-?book|"
            r"e-?reader|kindle|\bboox\b"
        )
        + _END,
        "phones_and_accessories",
        "tablet",
    ),
    (
        _NOT_A_CABLE
        + (
            r"smartphones?|mobile phones?|\bphones?\b|ტელეფონ|სმარტფონ|\biphone\b|"
            r"galaxy (?:s|a|z|m|note)\s?\d|\bpixel \d|\bredmi\b|\bpoco\b|\brealme\b|oneplus"
        )
        + _END,
        "phones_and_accessories",
        "smartphone",
    ),
    # --- Removable storage before cables: "USB flash drive" is storage ---
    (
        r"flash drive|usb flash|pendrive|memory card|flash cards?|micro ?sd|\bsd card|ფლეშ",
        "pc_components",
        "storage",
    ),
    # --- Audio amplifier boards before cables and adapters ---
    (r"amplifier|გამაძლიერებ", "audio_and_video", None),
    # --- Cables and adapters ---
    (r"\bhdmi\b", "cables_and_adapters", "hdmi"),
    (r"displayport|mini ?dp\b", "cables_and_adapters", "displayport"),
    (
        r"ethernet|\brj-?45\b|patch cord|lan cable|\bcat ?[5-8]e?\b|ქსელის კაბელ|\butp\b",
        "cables_and_adapters",
        "ethernet",
    ),
    (
        (
            r"power cable|power cord|კვების კაბელ|extension cord|დამაგრძელებ|surge protector|"
            r"power strip"
        ),
        "cables_and_adapters",
        "power_cable",
    ),
    (r"\busb\b|type-?c|lightning|micro ?usb", "cables_and_adapters", "usb"),
    # (?<!...) negative lookbehinds: pcshop.ge files GPUs under "Graphics Adapters".
    (
        r"(?<!graphics )(?<!video )adapter|ადაპტერ|გადამყვან|converter|\bhubs?\b|docking|splitter",
        "cables_and_adapters",
        "adapter",
    ),
    (r"\bcables?\b|კაბელ", "cables_and_adapters", None),
    # --- TVs after cables ("HDMI cable for TV" is a cable) ---
    (r"\btvs?\b|televis|ტელევიზორ", "audio_and_video", "tv"),
    # --- PC components; "CPU cooler" must come before the CPU rule ---
    (r"cpu cooler|liquid cool|water cool|thermal paste|თერმოპასტ", "pc_components", "cooling"),
    (
        (
            r"video ?card|graphics ?card|graphics adapters?|ვიდეო ?ბარათ|\bgeforce\b|\bradeon\b|"
            r"\b[rg]tx\s?\d{3,4}\b|\brx\s?\d{4}\b"
        ),
        "pc_components",
        "gpu",
    ),
    (
        r"processor|პროცესორ|\bcpu\b|\bryzen\s?\d|core\s?(?:i\d|ultra)|\bxeon\b|\bathlon\b",
        "pc_components",
        "cpu",
    ),
    (r"motherboard|mainboard|დედა ?დაფ|დედაპლატ", "pc_components", "motherboard"),
    (r"\bram\b|memory module|ოპერატიული|\bddr\d\b|\b(?:so-?)?dimm\b", "pc_components", "ram"),
    (r"\bssd\b|\bhdd\b|hard (?:disk|drive)|nvme|\bm\.2\b|მყარი დისკ", "pc_components", "storage"),
    # (?!ების): edisonstore.ge's "Microchips > კვების ბლოკების" means "(ICs) for power
    # supplies", not power supplies, so the plural-genitive form is left to the IC rule.
    (r"power suppl(?:y|ies)|კვების ბლოკ(?!ების)|\bpsu\b", "pc_components", "psu"),
    (
        (
            r"pc case|computer case|tower case|\bmidi tower|\bmid tower|full tower|chassis|"
            r"კორპუს|\bcases?\b"
        ),
        "pc_components",
        "case",
    ),
    (r"cooler|cooling|გაგრილ|\bfans?\b|ვენტილატორ|radiator", "pc_components", "cooling"),
    # --- LEDs last, so "LED monitor" stays a monitor ---
    (r"\bleds?\b|შუქდიოდ|სვეტოდიოდ", "electronic_components", "diode"),
]
# Compile once at import; re.IGNORECASE makes "HDMI" and "hdmi" match the same rule.
_COMPILED = [(re.compile(pattern, re.IGNORECASE), cat, sub) for pattern, cat, sub in _RULES]


def classify(text: str) -> tuple[str, str | None] | None:
    """Return (category, subcategory) for the first rule matching `text`, or None."""
    for rx, category, subcategory in _COMPILED:
        if rx.search(text):
            return category, subcategory
    return None


def url_words(url: str) -> str:
    """URL path as words: '/en/computers/gaming-laptops/' -> ' en computers gaming laptops '."""
    path = unquote(urlsplit(url).path)  # unquote: Georgian slugs are percent-encoded
    return re.sub(r"[-_/.]+", " ", path)


def map_category(
    breadcrumbs: list[str],
    *,
    name: str,
    url: str = "",
    url_rules: dict[str, str] | None = None,
) -> tuple[str, str | None] | None:
    """Map a product to (category, subcategory) with the keyword rules.

    Tries, in order:
      1. the off-topic check on the whole breadcrumb ("Electrical > Lighting > ...") ->
         out_of_scope;
      2. the store's breadcrumb from the deepest level up (deepest is most specific:
         "PC Hardware > CPU" -> "CPU"); a level without a subcategory ("Cables") takes
         the name's subcategory when the name agrees on the category ("HDMI cable");
      3. the product name;
      4. the store's own URL codes (`url_categories` in config/stores.yaml, e.g. chip.ge's
         "/cab333" is a cable), given as url_rules {path regex: "category[/subcategory]"};
      5. the words in the URL ("/en/mobile-phones/..." -> a phone).
    Returns None when nothing matches; the pipeline then tries the LLM's cached answer.
    """
    if breadcrumbs_out_of_scope(breadcrumbs):
        return OUT_OF_SCOPE_CATEGORY, None
    name_hit = classify(name) if name else None
    for level in reversed(breadcrumbs):
        if _same_text(level, name) or _CATCH_ALL.match(level):
            # comphouse.ge ends its breadcrumb with the product name itself; catch-all
            # sections ("Other Notebook Options") say nothing about the product.
            continue
        if hit := classify(level):
            # A broad section ("Dev boards", "Cables") gives no subcategory; the name may
            # refine it within the same category ("Arduino Uno" -> arduino).
            if hit[1] is None and name_hit and name_hit[0] == hit[0]:
                return name_hit
            return hit
    if name_hit:
        return name_hit
    if url and url_rules:
        path = unquote(urlsplit(url).path)
        for pattern, target in url_rules.items():
            if re.search(pattern, path, re.IGNORECASE):
                category, _, subcategory = target.partition("/")
                return category, subcategory or None
    if url and (hit := classify(url_words(url))):
        return hit
    return None


# Catch-all store sections: "Other Notebook Options", "Misc", "სხვა" (Georgian "other").
_CATCH_ALL = re.compile(r"^\s*(?:other|misc|miscellaneous|სხვა)\b", re.IGNORECASE)


def _same_text(a: str, b: str) -> bool:
    """True if two texts differ only in case and punctuation ('14-16″' vs '14-16"').

    "×" counts as "x": gamers.ge's breadcrumb repeats the name with "2×16" where the
    name says "2x16"; unmatched, that level filed its gaming PCs as GPUs ("RTX 5070").
    """

    def key(text: str) -> str:
        """Lowercase, × as x, without anything that isn't a letter or digit."""
        return re.sub(r"\W+", "", text.lower().replace("×", "x"))

    return key(a) == key(b)


def check_category_target(target: str) -> str:
    """Validate a "category" or "category/subcategory" string against TAXONOMY.

    Used for `url_categories` in config/stores.yaml, so a typo fails when the config is
    loaded instead of silently creating a category nobody searches. Returns the target.
    """
    category, _, subcategory = target.partition("/")
    if category not in TAXONOMY:
        raise ValueError(f"unknown category {category!r} (see TAXONOMY in catalog/categories.py)")
    if subcategory and subcategory not in TAXONOMY[category]:
        raise ValueError(f"{subcategory!r} is not a subcategory of {category!r}")
    return target


# ===== Scope: what counts as "IT and electronics" =====
# Store sections that are out of scope, as they appear in URLs and sitemap names
# (English slugs). Short words use \b so "sport" doesn't match "transport" and
# "iron" doesn't match "environment".
OUT_OF_SCOPE = re.compile(
    r"furniture|mattress|domestic-appliance|home-appliance|large-appliance|household|kitchen|"
    r"cookware|dishwasher|washing-machine|refrigerat|fridge|personal-care|self-care|beauty|"
    r"cosmetic|perfume|\bhair|shaver|epilat|massag|for-pets|\bpets?\b|clothing|apparel|fashion|"
    r"\bshoes|jewel|garden|\btoys?\b|\bkids?\b|\bbaby|bicycle|scooter|fitness|\bsport|camping|"
    r"\bfood|grocery|car-accessor|auto-?parts|\btires?\b|air-condition|conditioner|heater|"
    r"vacuum|\birons?\b|climate|telescope|solar-panel",
    re.IGNORECASE,
)
# The same sections in Georgian breadcrumbs (word stems).
OUT_OF_SCOPE_KA = re.compile(
    # სათამაშოებ = "toys"; not the bare სათამაშო, which also means "gaming"
    # (სათამაშო კომპიუტერი = gaming computer at gamers.ge).
    r"სამკაულ|ოქრო|ავეჯ|სამზარეულო|კოსმეტიკ|სილამაზ|პარფიუმ|სუნამო|თმის|სათამაშოებ|ტანსაცმ|"
    r"ფეხსაცმ|სპორტ|ცხოველ|ბავშვ|საყოფაცხოვრებო|ავტონაწილ|საბურავ|ლეიბ|საწოლ|ბაღის|კონდიციონერ|"
    r"გამათბობ|მტვერსასრუტ"
)


# Store sections that are off-topic for a tech parts finder but harmless in URLs, so they
# are checked only on a product's breadcrumb (never used to skip URLs during discovery):
# elshop.ge's lighting, wiring and ventilation sections ("Electrical > Switches and sockets").
OFF_TOPIC_BREADCRUMB = re.compile(
    r"\blighting\b|chandelier|luminaire|distribution panels?|switches and sockets|ventilation|"
    r"განათებ|ლუსტრ",
    re.IGNORECASE,
)


def url_out_of_scope(url: str) -> bool:
    """True if the URL (or sitemap URL) points into an out-of-scope store section."""
    parts = urlsplit(url)
    return bool(OUT_OF_SCOPE.search(unquote(parts.path + "?" + parts.query)))


def breadcrumbs_out_of_scope(breadcrumbs: list[str]) -> bool:
    """True if the store's category path names an out-of-scope section (English or Georgian)."""
    text = " > ".join(breadcrumbs)
    # Spaces -> hyphens so "Home Appliances" matches the URL-style "home-appliance".
    return bool(
        OUT_OF_SCOPE.search(re.sub(r"\s+", "-", text))
        or OUT_OF_SCOPE_KA.search(text)
        or OFF_TOPIC_BREADCRUMB.search(text)
    )


def keep_product(category: str, *, mixed_store: bool) -> bool:
    """Decide whether a scraped product is written to the catalog.

    Specialist stores: always. Off-topic products are kept, marked out_of_scope (hidden
    from search), so a rule change plus `higgs reclassify` can bring them back without a
    re-scrape. General stores and marketplaces (`mixed: true`): only products that landed
    in a real category, because most of what such stores sell isn't tech and would swamp
    the catalog.
    """
    return not (mixed_store and category in ("other", OUT_OF_SCOPE_CATEGORY))
