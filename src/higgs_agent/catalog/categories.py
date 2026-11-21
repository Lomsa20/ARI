"""Category taxonomy, keyword rules that map store categories onto it, and scope rules.

Every product gets a top-level `category` (e.g. "pc_components") and, when known, a
`subcategory` (e.g. "gpu"). The keyword rules below run first; products no rule
matches are classified by the LLM in batches (scrapers/llm_extract.py).

The scope rules decide what is "IT and electronics": store sections such as furniture,
kitchen or cosmetics are skipped before their pages are even downloaded.

Pipeline position: scrape -> [catalog] -> search -> agent. Used by scrapers/discover.py
(URL scope) and scrapers/pipeline.py (category mapping, product scope).
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

# ===== Taxonomy =====
# Top-level category -> its subcategories (from the project spec).
TAXONOMY: dict[str, list[str]] = {
    "pc_components": ["cpu", "gpu", "motherboard", "ram", "storage", "psu", "case", "cooling"],
    "computers": ["laptop", "desktop", "mini_pc"],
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
    "power": ["power_module", "battery", "charger"],
    "tools": ["soldering", "multimeter", "breadboard", "jumper_wires"],
    "other": [],
}
CATEGORY_KEYS = list(TAXONOMY)
SUBCATEGORY_KEYS = [sub for subs in TAXONOMY.values() for sub in subs]

# ===== Keyword rules =====
# (regex, category, subcategory), tried top to bottom; the first match wins, so the order
# matters. Patterns cover English and Georgian; Georgian ones are word stems (no \b),
# because Georgian words take endings (ლეპტოპი, ლეპტოპის, ლეპტოპები).
_RULES: list[tuple[str, str, str | None]] = [
    # --- Power first: "laptop charger" is a charger, not a laptop ---
    (r"\bchargers?\b|დამტენ", "power", "charger"),
    (
        r"\bbatter(?:y|ies)\b|ბატარე|აკუმულატორ|power ?bank|პაუერ ?ბანკ|\b18650\b|li-?ion|\blipo\b",
        "power",
        "battery",
    ),
    (
        (
            r"power module|\bbuck\b|boost converter|step[- ]?(?:down|up)|dc-dc|ac-dc|led driver|"
            r"led power supply|switching power supply|კვების მოდულ"
        ),
        "power",
        "power_module",
    ),
    # --- Tools ---
    (r"solder|შედუღ|hot air station", "tools", "soldering"),
    (r"multimeter|მულტიმეტრ|\btester\b|ტესტერ", "tools", "multimeter"),
    (r"breadboard|მაკეტის დაფ|პურის დაფ", "tools", "breadboard"),
    (r"jumper|dupont|ჯამპერ", "tools", "jumper_wires"),
    # --- Development boards ---
    (r"arduino|არდუინო", "dev_boards", "arduino"),
    (r"raspberry|\brpi\b", "dev_boards", "raspberry_pi"),
    (r"\besp[-\s]?32|\besp[-\s]?8266|nodemcu|\bwemos\b", "dev_boards", "esp32"),
    (r"\bstm32|blue ?pill", "dev_boards", "stm32"),
    (r"\bshields?\b|breakout|expansion board", "dev_boards", "shields_and_modules"),
    # --- Electronic components ---
    (r"sensor|სენსორ|датчик", "electronic_components", "sensor"),
    (r"transistor|ტრანზისტ|\bmosfet\b|\bigbt\b", "electronic_components", "transistor"),
    (r"resistor|რეზისტ|potentiometer|პოტენციომეტ|trimpot", "electronic_components", "resistor"),
    (r"capacitor|კონდენსატ", "electronic_components", "capacitor"),
    (r"\bdiodes?\b|დიოდ|zener|rectifier", "electronic_components", "diode"),
    (
        (
            r"\bics?\b|integrated circuit|microchip|მიკროსქემ|\bop-?amp\b|\beeprom\b|"
            r"voltage regulator|microcontroller|მიკროკონტროლ"
        ),
        "electronic_components",
        "ic",
    ),
    (r"\brelays?\b|რელე", "electronic_components", "relay"),
    (r"connector|კონექტორ|terminal block|pin header", "electronic_components", "connector"),
    # Buttons and switches are components, but the spec has no subcategory for them.
    (
        (
            r"push-?button|tact switch|toggle switch|rocker switch|micro ?switch|ღილაკ|ჩამრთველ|"
            r"გადამრთველ"
        ),
        "electronic_components",
        None,
    ),
    # --- Webcams before the "camera" rule below ---
    (r"webcam|web ?camera|ვებ ?კამერ", "peripherals", "webcam"),
    # --- Outside our taxonomy, so explicitly "other" (and never sent to the LLM classifier):
    # phones, tablets, watches, TVs, printers, cameras, phone cases, bags, laptop stands ---
    (
        (
            r"smartphone|\bphones?\b|ტელეფონ|tablet|პლანშეტ|\bipad\b|\biphone\b|"
            r"\bgalaxy (?:s|a|z|tab)\d*|smart ?watch|სმარტ საათ|\btv\b|televis|ტელევიზორ|"
            r"projector|პროექტორ|printer|პრინტერ|speaker|დინამიკ|camera|კამერ|\bcovers?\b|"
            r"screen protector|დამცავ|\bbags?\b|ჩანთ|backpack|sleeve|laptop (?:case|stand)|"
            r"cooling pad|laptop cooler"
        ),
        "other",
        None,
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
    # --- Computers before PC components: laptop names list their CPU, RAM and SSD ---
    (
        (
            r"laptop|notebook|ლეპტოპ|ნოუთბუქ|macbook|chromebook|ultrabook|ideapad|thinkpad|"
            r"vivobook|zenbook|inspiron|latitude|pavilion|elitebook|probook|expertbook|"
            r"\blegion\b|victus"
        ),
        "computers",
        "laptop",
    ),
    (r"mini ?pc|\bnuc\b|მინი კომპიუტერ|beelink|minisforum", "computers", "mini_pc"),
    (
        r"desktop pc|desktop computer|gaming pc|all-in-one|სისტემური ბლოკ|\bimac\b",
        "computers",
        "desktop",
    ),
    # --- Peripherals before cables: "USB keyboard" is a keyboard ---
    (r"monitor|მონიტორ", "peripherals", "monitor"),
    (r"keyboard|კლავიატურ", "peripherals", "keyboard"),
    (r"\bmouse\b|\bmice\b|მაუს|თაგვ", "peripherals", "mouse"),
    (r"headset|headphone|earphone|earbud|ყურსასმენ|airpods", "peripherals", "headset"),
    # --- Removable storage before cables: "USB flash drive" is storage ---
    (
        r"flash drive|usb flash|pendrive|memory card|micro ?sd|\bsd card|ფლეშ",
        "pc_components",
        "storage",
    ),
    # --- Cables and adapters ---
    (r"\bhdmi\b", "cables_and_adapters", "hdmi"),
    (r"displayport|mini ?dp\b", "cables_and_adapters", "displayport"),
    (
        r"ethernet|\brj-?45\b|patch cord|lan cable|\bcat ?[5-8]e?\b|ქსელის კაბელ|\butp\b",
        "cables_and_adapters",
        "ethernet",
    ),
    (
        r"power cable|power cord|კვების კაბელ|extension cord|დამაგრძელებ",
        "cables_and_adapters",
        "power_cable",
    ),
    (r"\busb\b|type-?c|lightning|micro ?usb", "cables_and_adapters", "usb"),
    (
        r"adapter|ადაპტერ|გადამყვან|converter|\bhubs?\b|docking|splitter",
        "cables_and_adapters",
        "adapter",
    ),
    (r"\bcables?\b|კაბელ", "cables_and_adapters", None),
    # --- PC components; "CPU cooler" must come before the CPU rule ---
    (r"cpu cooler|liquid cool|water cool|thermal paste|თერმოპასტ", "pc_components", "cooling"),
    (
        (
            r"video ?card|graphics ?card|ვიდეო ?ბარათ|\bgeforce\b|\bradeon\b|\b[rg]tx\s?\d{3,4}\b|"
            r"\brx\s?\d{4}\b"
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
    (r"power supply|კვების ბლოკ|\bpsu\b", "pc_components", "psu"),
    (
        r"pc case|computer case|tower case|\bmidi tower|\bmid tower|full tower|chassis|კორპუს|\bcase\b",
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
    breadcrumbs: list[str], *, name: str, url: str = ""
) -> tuple[str, str | None] | None:
    """Map a product to (category, subcategory) with the keyword rules.

    Tries, in order: the store's breadcrumb from the deepest level up (deepest is most
    specific: "PC Hardware > CPU" -> "CPU"), then the product name, then the URL words.
    Returns None when no rule matches; the pipeline then asks the LLM.
    """
    for level in reversed(breadcrumbs):
        if hit := classify(level):
            return hit
    for text in (name, url_words(url) if url else ""):
        if text and (hit := classify(text)):
            return hit
    return None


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
    r"სამკაულ|ოქრო|ავეჯ|სამზარეულო|კოსმეტიკ|სილამაზ|პარფიუმ|სუნამო|თმის|სათამაშო|ტანსაცმ|"
    r"ფეხსაცმ|სპორტ|ცხოველ|ბავშვ|საყოფაცხოვრებო|ავტონაწილ|საბურავ|ლეიბ|საწოლ|ბაღის|კონდიციონერ|"
    r"გამათბობ|მტვერსასრუტ"
)


def url_out_of_scope(url: str) -> bool:
    """True if the URL (or sitemap URL) points into an out-of-scope store section."""
    parts = urlsplit(url)
    return bool(OUT_OF_SCOPE.search(unquote(parts.path + "?" + parts.query)))


def breadcrumbs_out_of_scope(breadcrumbs: list[str]) -> bool:
    """True if the store's category path names an out-of-scope section (English or Georgian)."""
    text = " > ".join(breadcrumbs)
    # Spaces -> hyphens so "Home Appliances" matches the URL-style "home-appliance".
    return bool(OUT_OF_SCOPE.search(re.sub(r"\s+", "-", text)) or OUT_OF_SCOPE_KA.search(text))


def in_scope(category: str, breadcrumbs: list[str], *, mixed_store: bool) -> bool:
    """Decide whether a scraped product belongs in the catalog.

    Products from out-of-scope sections are always dropped. In general stores and
    marketplaces (`mixed: true`), products that ended up in "other" are dropped too,
    because most of what such stores sell isn't tech.
    """
    if breadcrumbs_out_of_scope(breadcrumbs):
        return False
    return not (mixed_store and category == "other")
