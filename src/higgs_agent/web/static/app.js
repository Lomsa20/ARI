/*
  Parts finder page logic (part C). Plain JavaScript, no build step.

  Flow for one search:
    1. GET /api/search      catalog results, shown at once (grouped cards)
    2. GET /api/stream      server-sent events: the AI agent's tool calls as they start and
                            end (catalog search, web search, live price check), its web
                            results, then its recommendation (agent/graph.py on the server)
  A new search closes the previous stream, which also stops the model on the server.

  Safety: every text from the server (product names, store data, the AI's answer) is put
  into the page with textContent, never innerHTML, so it can't inject markup. The AI may
  only cite products as "[n]"; citations outside the list it was given are dropped. The
  one link in its answer (the store of the pick) must be an http(s) URL.

  Pipeline position: scrape -> catalog -> search -> [user interface]. Served by
  src/higgs_agent/web/app.py.
*/
"use strict";

// ===== Texts in both languages =====
const TEXT = {
  en: {
    title: "Parts finder", skip: "Skip to results", searchLabel: "What do you need?",
    placeholder: "RTX 4060, Arduino Uno, ვიდეო ბარათი, BC547", search: "Search", try: "Try",
    filters: "Filters", category: "Category", all: "All", priceRange: "Price, GEL",
    minPrice: "Lowest price", maxPrice: "Highest price", from: "from", to: "to",
    inStockOnly: "In stock only", store: "Store", clearFilters: "Clear filters",
    suggestTitle: "Know a store we're missing?",
    suggestHelp: "Tell us its website. We check that it allows automated access and lists prices in GEL before adding it.",
    suggestLabel: "Store website", suggest: "Suggest",
    sortBy: "Sort by", relevance: "Relevance", priceLowHigh: "Price, low to high", mostStores: "Most stores",
    aiTitle: "AI pick", aiSub: "qwen3, running on this computer", hide: "Hide", show: "Show",
    fromWeb: "From the web (not verified)",
    footer: "Prices come from the stores' pages; each shows when it was checked. Always confirm on the store's site before buying.",
    products: (n) => (n === 1 ? "1 product" : `${n} products`),
    showing: (a, b, n) => `Showing ${a}–${b} of ${number(n)}`,
    topShowing: (n, a, b) => `Top ${number(n)} matches, showing ${a}–${b}`,
    pagesLabel: "Pages", firstPage: "First page", prevPage: "Previous page", nextPage: "Next page",
    lastPage: "Last page", pageN: (n) => `Page ${n}`, pageOf: (p, n) => `Page ${p} of ${n}`,
    sideOpen: "Chat & history", chatTab: "Chat", historyTab: "History", close: "Close",
    chatHelp: "Tell the agent more and it refines your last search: “only MSI”, “cheaper?”, “under 1500”, “for gaming”.",
    chatLabel: "Message to the agent", chatPlaceholder: "Add details…", send: "Send",
    newChat: "New conversation", chatEmpty: "Search for something, then add details here. Or just ask.",
    agentWorking: "Working…", openAt: (store) => `Open at ${store}`,
    historyEmpty: "No searches yet.", clearHistory: "Clear history",
    clearConfirm: "Delete the whole search history?", deleteEntry: "Delete this entry",
    searchedFor: (q) => `Searched: ${q}`,
    searching: "Searching…",
    didYouMean: "Did you mean",
    over_budget: (p) => `Nothing under ${money(p.max)}. The cheapest matches cost from ${money(p.cheapest)}.`,
    outside_filters: "Nothing in the chosen categories or stores. These are from the others.",
    out_of_stock: "Only out-of-stock matches were found.",
    closest: "No exact match. These are the closest products.",
    none: (q) => (q ? `Nothing found for “${q}”.` : "Nothing found with these filters."),
    tips: ["Use fewer or shorter words.", "Check the spelling or try the model number.", "Remove the price limit or other filters.", "Or browse a category:"],
    serverDown: "The server isn't answering. Is ./run.sh web still running?",
    inStock: "in stock", outOfStock: "out of stock", stockUnknown: "stock unknown",
    cheapest: "cheapest", aiPickBadge: "AI pick",
    checked: (when) => `Price checked ${when}`,
    checkedNow: "Price checked just now on the store's page",
    categoryLine: (sub, cat) => (sub ? `${sub} in ${cat}` : cat),
    writing: (s, usual) => `Working… ${s} s (usually about ${usual} s on this computer)`,
    // The agent's steps, one line under the search box, filled in as each step ends.
    flow: {
      catalog: (n) => `Searched catalog: ${number(n)} found`,
      liveRunning: (n) => `Checking ${n} prices live…`,
      live: (n, c) => `Checked ${n} prices live: ${c} changed`,
      webRunning: "Searching the web…",
      web: (n) => `Searched web: ${n} found`,
      webNone: "Searched web: nothing usable",
      again: (n) => `Searched again: ${n} found`,
      price: (store) => `Checked the price on ${store}`,
      thinking: "Thinking…",
      picked: "Picked",
      fallback: "Picked (simple pick: the AI took too long)",
    },
    liveNow: "checked live just now", liveFailed: "couldn't check live", wasPrice: (p) => `was ${p}`,
    webSearching: "Searching Georgian stores on the web…",
    webUnavailable: (r) => `Web search unavailable (${r}).`,
    aiUnavailable: "AI pick unavailable. Start Ollama (ollama serve) and check that qwen3:8b is pulled.",
    suggestStatus: {
      queued: (d) => `Thanks! ${d} is queued. We check robots.txt, bot protection and product data before adding it.`,
      known: (d) => `${d} is already in our store list.`,
      already_queued: (d) => `${d} is already waiting to be checked.`,
      invalid: () => "That doesn't look like a website address. Example: newshop.ge",
      error: () => "Couldn't send it. Is the server still running?",
    },
  },
  ka: {
    title: "ნაწილების მძებნელი", skip: "შედეგებზე გადასვლა", searchLabel: "რას ეძებთ?",
    placeholder: "RTX 4060, Arduino Uno, ვიდეო ბარათი, BC547", search: "ძიება", try: "სცადეთ",
    filters: "ფილტრები", category: "კატეგორია", all: "ყველა", priceRange: "ფასი, ლარი",
    minPrice: "მინიმალური ფასი", maxPrice: "მაქსიმალური ფასი", from: "დან", to: "მდე",
    inStockOnly: "მხოლოდ მარაგში", store: "მაღაზია", clearFilters: "ფილტრების გასუფთავება",
    suggestTitle: "იცით მაღაზია, რომელიც აქ არ არის?",
    suggestHelp: "მოგვწერეთ მისი ვებგვერდი. დამატებამდე ვამოწმებთ, რომ ავტომატურ წვდომას იძლევა და ფასები ლარშია.",
    suggestLabel: "მაღაზიის ვებგვერდი", suggest: "გაგზავნა",
    sortBy: "დალაგება", relevance: "შესაბამისობით", priceLowHigh: "ფასით, ზრდადობით", mostStores: "მაღაზიების რაოდენობით",
    aiTitle: "AI რჩევა", aiSub: "qwen3, ამ კომპიუტერზე", hide: "დამალვა", show: "ჩვენება",
    fromWeb: "ინტერნეტიდან (გადაუმოწმებელი)",
    footer: "ფასები მაღაზიების გვერდებიდანაა; თითოეულთან წერია, როდის შემოწმდა. ყიდვამდე გადაამოწმეთ მაღაზიის საიტზე.",
    products: (n) => `${n} პროდუქტი`,
    showing: (a, b, n) => `ნაჩვენებია ${a}–${b}, სულ ${number(n)}`,
    topShowing: (n, a, b) => `საუკეთესო ${number(n)} შედეგი, ნაჩვენებია ${a}–${b}`,
    pagesLabel: "გვერდები", firstPage: "პირველი გვერდი", prevPage: "წინა გვერდი", nextPage: "შემდეგი გვერდი",
    lastPage: "ბოლო გვერდი", pageN: (n) => `გვერდი ${n}`, pageOf: (p, n) => `გვერდი ${p}, სულ ${n}`,
    sideOpen: "ჩატი და ისტორია", chatTab: "ჩატი", historyTab: "ისტორია", close: "დახურვა",
    chatHelp: "უთხარით აგენტს მეტი და ის დააზუსტებს თქვენს ბოლო ძიებას: „მხოლოდ MSI“, „უფრო იაფი?“, „1500 ლარამდე“, „თამაშებისთვის“.",
    chatLabel: "შეტყობინება აგენტს", chatPlaceholder: "დაამატეთ დეტალები…", send: "გაგზავნა",
    newChat: "ახალი საუბარი", chatEmpty: "მოძებნეთ რამე და აქ დაამატეთ დეტალები. ან უბრალოდ იკითხეთ.",
    agentWorking: "მუშაობს…", openAt: (store) => `გახსნა: ${store}`,
    historyEmpty: "ჯერ არაფერი მოგიძებნიათ.", clearHistory: "ისტორიის გასუფთავება",
    clearConfirm: "წავშალოთ მთელი ძიების ისტორია?", deleteEntry: "ამ ჩანაწერის წაშლა",
    searchedFor: (q) => `მოიძებნა: ${q}`,
    searching: "ძიება…",
    didYouMean: "ხომ არ გულისხმობდით",
    over_budget: (p) => `${money(p.max)}-მდე ვერაფერი მოიძებნა. ყველაზე იაფი შესაბამისი პროდუქტი ${money(p.cheapest)}-დან იწყება.`,
    outside_filters: "არჩეულ კატეგორიებსა და მაღაზიებში ვერაფერი მოიძებნა. ეს შედეგები სხვებიდანაა.",
    out_of_stock: "მოიძებნა მხოლოდ მარაგში არმყოფი პროდუქტები.",
    closest: "ზუსტი დამთხვევა ვერ მოიძებნა. ეს ყველაზე ახლო პროდუქტებია.",
    none: (q) => (q ? `„${q}“ ვერ მოიძებნა.` : "ამ ფილტრებით ვერაფერი მოიძებნა."),
    tips: ["გამოიყენეთ ნაკლები ან მოკლე სიტყვები.", "შეამოწმეთ მართლწერა ან სცადეთ მოდელის კოდი.", "მოხსენით ფასის ლიმიტი ან სხვა ფილტრები.", "ან დაათვალიერეთ კატეგორია:"],
    serverDown: "სერვერი არ პასუხობს. ./run.sh web ისევ მუშაობს?",
    inStock: "მარაგშია", outOfStock: "არ არის მარაგში", stockUnknown: "მარაგი უცნობია",
    cheapest: "ყველაზე იაფი", aiPickBadge: "AI რჩევა",
    checked: (when) => `ფასი შემოწმდა: ${when}`,
    checkedNow: "ფასი ახლახან შემოწმდა მაღაზიის გვერდზე",
    categoryLine: (sub, cat) => (sub ? `${cat}: ${sub}` : cat),
    writing: (s, usual) => `მუშაობს… ${s} წმ (ამ კომპიუტერზე ჩვეულებრივ დაახლოებით ${usual} წმ)`,
    flow: {
      catalog: (n) => `კატალოგში ძიება: ნაპოვნია ${number(n)}`,
      liveRunning: (n) => `${n} ფასის შემოწმება მაღაზიებში…`,
      live: (n, c) => `${n} ფასი შემოწმდა მაღაზიებში: შეიცვალა ${c}`,
      webRunning: "ინტერნეტით ძიება…",
      web: (n) => `ინტერნეტით ძიება: ნაპოვნია ${n}`,
      webNone: "ინტერნეტით ძიება: გამოსადეგი ვერაფერი მოიძებნა",
      again: (n) => `ხელახალი ძიება: ნაპოვნია ${n}`,
      price: (store) => `ფასის შემოწმება: ${store}`,
      thinking: "ფიქრობს…",
      picked: "არჩეულია",
      fallback: "არჩეულია (მარტივი არჩევანი: AI-მ ძალიან დიდხანს იფიქრა)",
    },
    liveNow: "ახლახან შემოწმდა", liveFailed: "ვერ შემოწმდა", wasPrice: (p) => `იყო ${p}`,
    webSearching: "ქართულ მაღაზიებში ძიება ინტერნეტით…",
    webUnavailable: (r) => `ინტერნეტით ძიება ვერ მოხერხდა (${r}).`,
    aiUnavailable: "AI რჩევა მიუწვდომელია. ჩართეთ Ollama (ollama serve) და შეამოწმეთ, რომ qwen3:8b ჩამოტვირთულია.",
    suggestStatus: {
      queued: (d) => `გმადლობთ! ${d} რიგშია. დამატებამდე შევამოწმებთ robots.txt-ს, ბოტებისგან დაცვას და პროდუქტების მონაცემებს.`,
      known: (d) => `${d} უკვე ჩვენს სიაშია.`,
      already_queued: (d) => `${d} უკვე ელოდება შემოწმებას.`,
      invalid: () => "ეს ვებგვერდის მისამართს არ ჰგავს. მაგალითად: newshop.ge",
      error: () => "გაგზავნა ვერ მოხერხდა. სერვერი ისევ მუშაობს?",
    },
  },
};

// Category and subcategory names (keys of TAXONOMY in catalog/categories.py): [en, ka].
const CATEGORY = {
  pc_components: ["PC components", "კომპიუტერის ნაწილები"], computers: ["Computers", "კომპიუტერები"],
  peripherals: ["Peripherals", "პერიფერია"], networking: ["Networking", "ქსელური მოწყობილობები"],
  cables_and_adapters: ["Cables and adapters", "კაბელები და ადაპტერები"],
  dev_boards: ["Development boards", "სამონტაჟო დაფები"],
  electronic_components: ["Electronic components", "ელექტრონული კომპონენტები"],
  power: ["Power", "კვება"], tools: ["Tools", "ხელსაწყოები"],
  phones_and_accessories: ["Phones and accessories", "ტელეფონები და აქსესუარები"],
  printers_and_ink: ["Printers and ink", "პრინტერები და კარტრიჯები"], gaming: ["Gaming", "გეიმინგი"],
  audio_and_video: ["Audio and video", "აუდიო და ვიდეო"],
  cameras_and_security: ["Cameras and security", "კამერები და დაცვა"], other: ["Other", "სხვა"],
};
const SUBCATEGORY = {
  cpu: ["CPU", "პროცესორი"], gpu: ["GPU", "ვიდეობარათი"], motherboard: ["Motherboard", "დედაპლატა"],
  ram: ["RAM", "ოპერატიული მეხსიერება"], storage: ["Storage", "მეხსიერების დისკი"],
  psu: ["Power supply", "კვების ბლოკი"], case: ["PC case", "კორპუსი"], cooling: ["Cooling", "გაგრილება"],
  laptop: ["Laptop", "ლეპტოპი"], desktop: ["Desktop", "დესკტოპი"], mini_pc: ["Mini PC", "მინი კომპიუტერი"],
  laptop_accessory: ["Laptop accessory", "ლეპტოპის აქსესუარი"], monitor: ["Monitor", "მონიტორი"],
  keyboard: ["Keyboard", "კლავიატურა"], mouse: ["Mouse", "მაუსი"], headset: ["Headset", "ყურსასმენი"],
  webcam: ["Webcam", "ვებკამერა"], router: ["Router", "როუტერი"], switch: ["Network switch", "სვიჩი"],
  access_point: ["Access point", "წვდომის წერტილი"], network_card: ["Network card", "ქსელის ბარათი"],
  hdmi: ["HDMI", "HDMI"], displayport: ["DisplayPort", "DisplayPort"], usb: ["USB", "USB"],
  ethernet: ["Ethernet", "Ethernet"], power_cable: ["Power cable", "კვების კაბელი"],
  adapter: ["Adapter", "ადაპტერი"], arduino: ["Arduino", "Arduino"], raspberry_pi: ["Raspberry Pi", "Raspberry Pi"],
  esp32: ["ESP32", "ESP32"], stm32: ["STM32", "STM32"], shields_and_modules: ["Modules and shields", "მოდულები"],
  transistor: ["Transistor", "ტრანზისტორი"], resistor: ["Resistor", "რეზისტორი"],
  capacitor: ["Capacitor", "კონდენსატორი"], diode: ["Diode", "დიოდი"], ic: ["IC", "მიკროსქემა"],
  sensor: ["Sensor", "სენსორი"], relay: ["Relay", "რელე"], connector: ["Connector", "კონექტორი"],
  power_module: ["Power module", "კვების მოდული"], battery: ["Battery", "ბატარეა"],
  charger: ["Charger", "დამტენი"], ups: ["UPS", "უწყვეტი კვების წყარო"],
  soldering: ["Soldering", "სარჩილავი"], multimeter: ["Multimeter", "მულტიმეტრი"],
  breadboard: ["Breadboard", "მაკეტის დაფა"], jumper_wires: ["Jumper wires", "ჯამპერები"],
  smartphone: ["Smartphone", "სმარტფონი"], tablet: ["Tablet", "პლანშეტი"], wearable: ["Smartwatch", "სმარტ საათი"],
  phone_case: ["Phone case", "ქეისი"], screen_protector: ["Screen protector", "დამცავი მინა"],
  phone_holder: ["Phone holder", "დამჭერი"], printer: ["Printer", "პრინტერი"],
  ink_and_toner: ["Ink and toner", "კარტრიჯი"], scanner: ["Scanner", "სკანერი"],
  console: ["Console", "კონსოლი"], game: ["Game", "თამაში"], controller: ["Controller", "ჯოისტიკი"],
  gaming_furniture: ["Gaming chair or desk", "სათამაშო ავეჯი"], vr_headset: ["VR headset", "VR სათვალე"],
  speaker: ["Speaker", "დინამიკი"], microphone: ["Microphone", "მიკროფონი"], tv: ["TV", "ტელევიზორი"],
  projector: ["Projector", "პროექტორი"], security_camera: ["Security camera", "სათვალთვალო კამერა"],
  video_recorder: ["Video recorder", "ვიდეოჩამწერი"], intercom: ["Intercom", "დომოფონი"], camera: ["Camera", "კამერა"],
};

// ===== State =====
let lang = "en";          // UI language: "en" or "ka"
let meta = null;          // /api/meta: categories, stores, examples
let last = null;          // the last /api/search answer (re-rendered on a language switch)
let lastWeb = null;       // the last web event (re-rendered on a language switch)
let stream = null;        // the open EventSource, closed when a new search starts
let page = 1;             // the results page shown (1-based); kept in the URL as ?page=N
let thread = null;        // the chat conversation (the server remembers it by this id)
let chatLog = [];         // the chat panel's messages: {role, text, steps, link, running, error}
let sideTab = "chat";     // the side panel's open tab: chat / history
let aiTimer = null;       // interval updating "Writing… 12 s"
let aiRefs = [];          // card ids in the order the AI numbered them ([1] = aiRefs[0])
let aiText = "";          // the AI's answer
let aiSteps = [];         // the agent's tool calls: {n, name, args, by, done: tool_done data or null}
let flow = {};            // the agent's own steps so far: {catalog, liveCount, live, fallback, picked}
let liveByUrl = {};       // offer URL -> its live check {price, in_stock, was, status} (this search)
let aiLink = null;        // {url, store} of the pick: its store name in the answer links there
let aiRunning = false;    // between ai_start and the answer (or an error)

const $ = (id) => document.getElementById(id);
const t = (key) => TEXT[lang][key];
const locale = () => (lang === "ka" ? "ka-GE" : "en-GB");

/** A count as "2,832" (or the Georgian number format). */
function number(value) { return new Intl.NumberFormat(locale()).format(value); }

/** A price as "1,599 ₾" (or the Georgian number format); "?" when unknown. */
function money(value) {
  if (value === null || value === undefined) return "?";
  return `${new Intl.NumberFormat(locale(), { maximumFractionDigits: 2 }).format(value)} ₾`;
}

/** A category name, or the key itself when it is new to this page. */
function categoryName(key) { return (CATEGORY[key] || [key, key])[lang === "ka" ? 1 : 0]; }
function subcategoryName(key) { return key ? (SUBCATEGORY[key] || [key, key])[lang === "ka" ? 1 : 0] : ""; }

/** Create an element with a class and text (textContent: never interpreted as HTML). */
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

// ===== Language =====
/** Switch the UI language: static texts, then the current results again. remember=true
    (a click on ქა/EN) saves the choice; the automatic first choice is not saved. */
function setLanguage(next, remember = false) {
  lang = next;
  if (remember) {
    try { localStorage.setItem("lang", lang); } catch (e) { /* private mode: not remembered */ }
  }
  document.documentElement.lang = lang;
  document.title = t("title");
  document.querySelectorAll("[data-i18n]").forEach((node) => { node.textContent = t(node.dataset.i18n); });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((node) => { node.placeholder = t(node.dataset.i18nPlaceholder); });
  document.querySelectorAll(".lang-switch button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
  updateAiToggle();
  if (meta) renderFilterOptions();
  if (last) renderResults(last);
  if (lastWeb) renderWeb(lastWeb);
  renderStepLine();
  if (aiText) renderAiText();
  renderChat();
  if (!$("side").hidden && sideTab === "history") loadHistory();
}

// ===== Filters =====
/** Category radios and store checkboxes, with product counts, from /api/meta. */
function renderFilterOptions() {
  const params = new URLSearchParams(location.search);
  const chosen = params.get("category") || "";
  const catBox = $("category-options");
  catBox.replaceChildren();
  const options = [{ key: "", count: null }, ...meta.categories];
  for (const c of options) {
    const label = el("label", "check");
    const input = el("input");
    input.type = "radio"; input.name = "category"; input.value = c.key; input.checked = c.key === chosen;
    label.append(input, el("span", null, c.key ? categoryName(c.key) : t("all")));
    if (c.count !== null) label.append(el("span", "count", String(c.count)));
    catBox.append(label);
  }
  const chosenStores = params.getAll("store");
  const storeBox = $("store-options");
  storeBox.replaceChildren();
  for (const s of meta.stores) {
    const label = el("label", "check");
    const input = el("input");
    input.type = "checkbox"; input.name = "store"; input.value = s.domain; input.checked = chosenStores.includes(s.domain);
    label.append(input, el("span", null, s.domain), el("span", "count", String(s.count)));
    storeBox.append(label);
  }
  updateFilterCount();
}

/** The current search as URL parameters (also kept in the address bar for reload/sharing). */
function currentParams() {
  const params = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) params.set("q", q);
  const cat = document.querySelector('input[name="category"]:checked');
  if (cat && cat.value) params.append("category", cat.value);
  document.querySelectorAll('input[name="store"]:checked').forEach((s) => params.append("store", s.value));
  if ($("min-price").value) params.set("min_price", $("min-price").value);
  if ($("max-price").value) params.set("max_price", $("max-price").value);
  if (!$("in-stock").checked) params.set("in_stock", "false");
  if ($("sort").value !== "relevance") params.set("sort", $("sort").value);
  if (page > 1) params.set("page", String(page));  // page 1 is the default: no parameter
  return params;
}

/** "Filters (2)" on the phone toggle: how many filters are set. */
function updateFilterCount() {
  const p = currentParams();
  const n = p.getAll("category").length + p.getAll("store").length + (p.has("min_price") ? 1 : 0)
    + (p.has("max_price") ? 1 : 0) + (p.has("in_stock") ? 1 : 0);
  $("filters-toggle").textContent = n ? `${t("filters")} (${n})` : t("filters");
}

// ===== Search =====
/** Without a query there is nothing to be relevant to: hide "Relevance" and fall back to
    "Most stores". Hidden + disabled, because some browsers ignore hidden on <option>. */
function updateSortOptions() {
  const relevance = $("sort").querySelector('option[value="relevance"]');
  const noQuery = !$("q").value.trim();
  relevance.hidden = relevance.disabled = noQuery;
  if (noQuery && $("sort").value === "relevance") $("sort").value = "stores";
  if (!noQuery && $("sort").value === "stores" && !new URLSearchParams(location.search).get("sort")) {
    $("sort").value = "relevance";  // a new query starts from relevance, not the browse order
  }
}

/** Run a search: catalog results now, then (page 1 only) the stream with the AI agent.

    to: the page to show; every new query, filter or sort starts at page 1 (the default).
    push: a page link was clicked, so the browser's back button should return here.
    fromHistory: back/forward restored this URL already; don't write a new entry. */
async function search({ to = 1, push = false, fromHistory = false, fresh = false, keepStream = false } = {}) {
  const pageChanged = to !== page;
  page = to;
  updateSortOptions();
  const params = currentParams();
  const url = params.toString() ? `?${params}` : location.pathname;
  if (!fromHistory) history[push ? "pushState" : "replaceState"](null, "", url);
  updateFilterCount();
  if (!keepStream) {  // a chat turn's stream feeds this search's AI panel: keep it
    if (stream) { stream.close(); stream = null; }   // also stops the model on the server
    resetAi(); resetWeb();
  }
  // No query and no filters: browse the whole catalog (most stores first), page by page.
  $("result-count").textContent = t("searching");
  $("results").setAttribute("aria-busy", "true");
  try {
    // record=true: a new search typed (or a chip, or a history entry) goes into the history.
    const response = await fetch(`/api/search?${params}${fresh && params.has("q") ? "&record=true" : ""}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    last = await response.json();
  } catch (e) {
    last = null;
    $("cards").replaceChildren(); $("empty").hidden = true;
    $("result-count").textContent = "";
    showMessage(t("serverDown"), true);
    return;
  } finally {
    $("results").removeAttribute("aria-busy");
  }
  if (last.page !== page) {
    // A page past the end shows the last page; the address bar says so too.
    page = last.page;
    history.replaceState(null, "", `?${currentParams()}`);
  }
  renderResults(last);
  if ((push || fromHistory) && pageChanged) $("results").scrollIntoView({ block: "start" });
  // The AI pick and web results belong to page 1 of a search (not to browsing). A new
  // search starts a chat conversation (thread) and passes its history row, so the
  // answer lands in both.
  if (page === 1 && params.has("q") && !keepStream) {
    const streamParams = new URLSearchParams(params);
    if (fresh && thread) streamParams.set("thread", thread);
    if (fresh && last.history_id) streamParams.set("history_id", String(last.history_id));
    openStream(`/api/stream?${streamParams}`, fresh ? chatHooks() : {});
  }
}

/** A new search from the search box or an example chip: start fresh. The category goes
    back to "All" (a category chosen while browsing hid every HDMI cable from a later
    "HDMI კაბელი" search); sort, language and the other filters stay. A category picked
    after this filters the new search as usual. */
function freshSearch() {
  document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
  beginSearch();
}

/** A new search the user asked for: a new chat conversation whose first turn is this
    search (the chat panel shows it, and the agent's answer when it arrives). */
function beginSearch() {
  thread = newThread();
  const q = $("q").value.trim();
  chatLog = q ? [{ role: "user", text: q }, { role: "agent", running: true, steps: "" }] : [];
  renderChat();
  search({ fresh: true });
}

/** One line under the results bar; error=true makes it red. */
function showMessage(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
  $("message").hidden = !text;
}

/** Results bar, explanation line, did-you-mean and the cards. */
function renderResults(data) {
  const kind = data.kind;
  const cards = data.cards;
  // "Showing 25–48 of 2,832", or "Top 240 matches, …" when the ranking stopped there.
  const first = (data.page - 1) * data.page_size + 1, lastShown = first + cards.length - 1;
  $("result-count").textContent = !cards.length ? ""
    : data.top ? t("topShowing")(data.total, first, lastShown) : t("showing")(first, lastShown, data.total);
  renderPager(data);

  // Did you mean: a button that searches for the corrected text.
  const dym = $("did-you-mean");
  dym.replaceChildren();
  if (data.did_you_mean) {
    const button = el("button", "link-button", data.did_you_mean);
    button.type = "button";
    button.addEventListener("click", () => { $("q").value = data.did_you_mean; search(); });
    dym.append(`${t("didYouMean")} `, button, "?");
  }
  dym.hidden = !data.did_you_mean;

  // What the search had to relax (worded here, in the UI language).
  const p = data.message.params;
  const explain = { over_budget: () => t("over_budget")(p), outside_filters: () => t("outside_filters"),
    out_of_stock: () => t("out_of_stock"), closest: () => t("closest") }[kind];
  showMessage(explain ? explain() : "");

  $("cards").replaceChildren(...cards.map(renderCard));
  applyLive();  // a re-render (language switch) keeps the live marks
  renderEmpty(kind === "none" ? data.query : null, kind === "none");
  markAiPick();
}

// ===== Pages =====
/** The page links under the results: « ‹ 1 2 3 4 … 118 › », or "‹ 3 / 118 ›" on a phone
    (CSS shows one or the other). Links carry the full URL, so opening one in a new tab
    works; a plain click loads the page here and adds a history entry. */
function renderPager(data) {
  const nav = $("pager");
  nav.hidden = data.pages <= 1;
  if (nav.hidden) return;
  nav.setAttribute("aria-label", t("pagesLabel"));
  const current = data.page, pages = data.pages;

  /** A link to page n (or the current page, which is not a link). */
  const link = (n, text, label) => {
    if (n === current && text === String(n)) {
      const here = el("span", "page-link current", text);
      here.setAttribute("aria-current", "page");
      here.setAttribute("aria-label", t("pageN")(n));
      return here;
    }
    const a = el("a", "page-link", text);
    const params = currentParams();
    if (n > 1) params.set("page", String(n)); else params.delete("page");
    a.href = `?${params}`;
    a.setAttribute("aria-label", label || t("pageN")(n));
    a.addEventListener("click", (e) => { e.preventDefault(); search({ to: n, push: true }); });
    return a;
  };
  const item = (node) => { const li = el("li"); li.append(node); return li; };

  // Numbers: the first and last always, two either side of the current one, "…" between.
  const numbers = new Set([1, pages]);
  for (let n = current - 2; n <= current + 2; n++) if (n >= 1 && n <= pages) numbers.add(n);
  const full = [];
  if (current > 1) full.push(item(link(1, "«", t("firstPage"))), item(link(current - 1, "‹", t("prevPage"))));
  let previous = 0;
  for (const n of [...numbers].sort((a, b) => a - b)) {
    if (n > previous + 1) full.push(item(el("span", "page-gap", "…")));
    full.push(item(link(n, String(n))));
    previous = n;
  }
  if (current < pages) full.push(item(link(current + 1, "›", t("nextPage"))), item(link(pages, "»", t("lastPage"))));
  $("pager-full").replaceChildren(...full);

  // Phone: previous, "3 / 118", next.
  const compact = [];
  if (current > 1) compact.push(link(current - 1, "‹", t("prevPage")));
  const where = el("span", "page-where", `${current} / ${pages}`);
  where.setAttribute("aria-label", t("pageOf")(current, pages));
  compact.push(where);
  if (current < pages) compact.push(link(current + 1, "›", t("nextPage")));
  $("pager-compact").replaceChildren(...compact);
}

/** Fill the search form from the address bar (first load, and back/forward). */
function formFromUrl(params) {
  $("q").value = params.get("q") || "";
  $("min-price").value = params.get("min_price") || "";
  $("max-price").value = params.get("max_price") || "";
  $("in-stock").checked = params.get("in_stock") !== "false";
  $("sort").value = ["price", "stores"].includes(params.get("sort")) ? params.get("sort")
    : params.get("q") ? "relevance" : "stores";
  page = Math.max(1, parseInt(params.get("page"), 10) || 1);
  if (meta) renderFilterOptions();  // category and stores from the URL
  updateSortOptions();
}

/** The empty state: what to try next, plus category chips to browse. */
function renderEmpty(query, show) {
  const box = $("empty");
  box.replaceChildren();
  box.hidden = !show;
  if (!show) return;
  box.append(el("p", "panel-title", t("none")(query)));
  const tips = t("tips");
  const list = el("ul");
  tips.slice(0, 3).forEach((tip) => list.append(el("li", null, tip)));
  box.append(list, el("p", "muted", tips[3]));
  const chips = el("div", "chip-list");
  (meta ? meta.categories : []).slice(0, 8).forEach((c) => {
    const chip = el("button", "chip", categoryName(c.key));
    chip.type = "button";
    chip.addEventListener("click", () => {
      $("q").value = "";
      document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === c.key; });
      search();
    });
    chips.append(chip);
  });
  box.append(chips);
}

/** One result card: name, "GPU in PC components", part numbers, one row per store. */
// ===== Product pictures =====
// Line icons (24x24, stroke) shown when a product has no picture: one per category.
const CATEGORY_ICON = {
  pc_components: "M7 7h10v10H7zM10 10h4v4h-4zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4",
  computers: "M4 5h16v10H4zM2 19h20",
  peripherals: "M12 3c-3.3 0-6 2.7-6 6v6c0 3.3 2.7 6 6 6s6-2.7 6-6V9c0-3.3-2.7-6-6-6zM12 3v6",
  networking: "M2 9a15 15 0 0 1 20 0M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0M12 20h.01",
  cables_and_adapters: "M9 2v5M15 2v5M6 7h12v4a6 6 0 0 1-12 0zM12 17v5",
  dev_boards: "M3 5h18v14H3zM7 9h.01M11 9h.01M7 13h4M15 9h3v6h-3z",
  electronic_components: "M2 12h4l2-4 3 8 3-8 3 8 2-4h3",
  power: "M13 2 4 14h7l-1 8 9-12h-7z",
  tools: "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z",
  phones_and_accessories: "M7 2h10v20H7zM11 18h2",
  printers_and_ink: "M6 9V2h12v7M6 18H4v-7h16v7h-2M6 14h12v8H6z",
  gaming: "M6 8h12a4 4 0 0 1 4 4v1a3 3 0 0 1-5.4 1.8L15 13H9l-1.6 1.8A3 3 0 0 1 2 13v-1a4 4 0 0 1 4-4zM7 10v4M5 12h4M15.5 11h.01M18 12.5h.01",
  audio_and_video: "M3 14v-2a9 9 0 0 1 18 0v2M3 14h4v6H3zM17 14h4v6h-4z",
  cameras_and_security: "M2 8h4l2-3h8l2 3h4v12H2zM12 17a4 4 0 1 0 0-8 4 4 0 0 0 0 8z",
  other: "M21 8 12 3 3 8v8l9 5 9-5zM3 8l9 5 9-5M12 13v8",
};

/** The card's picture: its thumbnail on a light square tile (lazy, with width and height
    set so nothing jumps while it loads; 320 px on sharp screens), or the category's
    icon when there is no picture. */
function renderThumb(card) {
  const tile = el("div", "thumb");
  if (card.thumb) {
    const img = el("img");
    img.src = card.thumb.small;
    img.srcset = `${card.thumb.small} 1x, ${card.thumb.large} 2x`;
    img.width = 160; img.height = 160;  // the box CSS scales; the ratio reserves the space
    img.loading = "lazy"; img.decoding = "async";
    img.alt = card.name;
    // A thumbnail that fails to load (deleted file): show the icon instead of a broken image.
    img.addEventListener("error", () => tile.replaceChildren(categoryIcon(card.category)), { once: true });
    tile.append(img);
  } else {
    tile.classList.add("no-image");
    tile.append(categoryIcon(card.category));
  }
  return tile;
}

/** The category's line icon as an inline SVG (decorative: the name says what it is). */
function categoryIcon(category) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", CATEGORY_ICON[category] || CATEGORY_ICON.other);
  svg.append(path);
  return svg;
}

function renderCard(card) {
  const node = el("article", "card");
  node.id = card.id;
  node.tabIndex = -1;  // focusable, so an AI citation can move focus to it
  node.append(renderThumb(card));
  const body = el("div", "card-body");  // everything except the picture
  node.append(body);
  const head = el("div", "card-head");
  head.append(el("h3", "card-name", card.name));
  body.append(head);

  const metaLine = el("div", "card-meta");
  metaLine.append(el("span", "muted", t("categoryLine")(subcategoryName(card.subcategory), categoryName(card.category))));
  if (card.part_numbers.length) metaLine.append(el("span", "part", card.part_numbers.join(", ")));
  body.append(metaLine);

  // The "cheapest" badge only compares different stores (one store's own offers aren't
  // a price comparison).
  const manyStores = new Set(card.offers.map((o) => o.store)).size >= 2;
  const offers = el("ul", "offers");
  for (const o of card.offers) {
    const out = o.in_stock === false;
    const row = el("li", "offer" + (out ? " out" : ""));
    row.dataset.url = o.url;  // the live check finds the row by its URL
    const link = el("a", "store", o.store);  // the store name itself is the link
    link.href = o.url; link.target = "_blank"; link.rel = "noopener noreferrer";
    row.append(link);
    // Only the exceptions get a label: "cheapest" and "out of stock" ("in stock" is the norm).
    const tags = el("span", "tags");
    if (manyStores && o.url === card.cheapest) tags.append(el("span", "badge-cheapest", t("cheapest")));
    if (out) tags.append(el("span", "tag out", t("outOfStock")));
    row.append(tags);
    const price = el("span", "price" + (manyStores && o.url === card.cheapest ? " best" : ""));
    if (o.original_price && o.price && o.original_price > o.price) {
      price.append(el("span", "was", money(o.original_price)));
      price.append(el("span", "discount", `−${Math.round(100 * (1 - o.price / o.original_price))}% `));
    }
    price.append(money(o.price));
    // When this price was read, as a tooltip ("Price checked yesterday"); also spelled out
    // for screen readers, which don't read tooltips reliably.
    const when = priceChecked(o);
    price.title = when;
    price.append(el("span", "visually-hidden", ` (${when})`));
    row.append(price);
    offers.append(row);
  }
  body.append(offers);
  return node;
}

/** "Price checked yesterday" / "3 days ago" in the UI language; web rows: "just now". */
function priceChecked(offer) {
  if (offer.source === "web") return t("checkedNow");
  const today = new Date(new Date().toISOString().slice(0, 10));  // midnight UTC today
  const days = Math.round((new Date(offer.checked) - today) / 86400000);  // ms per day
  const relative = new Intl.RelativeTimeFormat(locale(), { numeric: "auto" }).format(days, "day");
  return t("checked")(relative);
}

// ===== Web results and the AI pick (server-sent events) =====
/** Open /api/stream for this search and handle its events. */
function openStream(url, hooks = {}) {
  stream = new EventSource(url);
  const on = (name, handler) => stream.addEventListener(name, (e) => handler(JSON.parse(e.data)));
  on("web_start", () => { $("web-section").hidden = false; $("web-status").textContent = t("webSearching"); });
  on("web", (data) => { lastWeb = data; renderWeb(data); });
  on("ai_start", (data) => startAi(data.refs));
  on("agent_catalog", (data) => { flow.catalog = data; renderStepLine(); });
  on("live", (data) => {
    flow.live = data;
    for (const r of data.results) liveByUrl[r.url] = r;
    renderStepLine();
    applyLive();
  });
  on("fallback", () => { flow.fallback = true; renderStepLine(); });
  on("tool_start", (data) => { aiSteps.push({ ...data, done: null }); renderStepLine(); });
  on("tool_done", (data) => {
    const step = aiSteps.find((s) => s.n === data.n);
    if (step) { step.done = data; renderStepLine(); }
  });
  on("ai_done", (data) => {
    flow.picked = true; renderStepLine();
    if (meta && data.ai_seconds) meta.ai_seconds = data.ai_seconds;
    aiRefs = data.refs || aiRefs; aiLink = data.link || null; aiText = data.text; finishAi();
    if (hooks.done) hooks.done(data);
  });
  on("ai_error", () => { aiText = ""; finishAi(t("aiUnavailable")); if (hooks.error) hooks.error(); });
  on("request", (data) => { if (hooks.request) hooks.request(data); });  // a chat turn's merged request
  on("done", () => { stream.close(); stream = null; });
  // A broken connection: stop retrying (EventSource would reconnect and re-run the model).
  stream.onerror = () => {
    if (stream) { stream.close(); stream = null; }
    const failed = aiRunning && !aiText;
    finishAi(failed ? t("aiUnavailable") : null);
    if (failed && hooks.error) hooks.error();
  };
}

/** The "From the web (not verified)" section. */
function renderWeb(data) {
  $("web-section").hidden = false;
  if (data.status === "ok") {
    $("web-status").textContent = "";
    $("web-cards").replaceChildren(...data.cards.map(renderCard));
    $("empty").hidden = true;  // web results answer the request after all
  } else {
    $("web-status").textContent = t("webUnavailable")(data.reason);
    $("web-cards").replaceChildren();
  }
  markAiPick();
}

function resetWeb() {
  lastWeb = null;
  $("web-section").hidden = true; $("web-status").textContent = ""; $("web-cards").replaceChildren();
}

/** Show the AI panel in its "writing" state, with a running timer. */
function startAi(refs) {
  aiRefs = refs; aiText = ""; aiSteps = []; aiLink = null; aiRunning = true;
  flow = { started: true }; liveByUrl = {};
  renderStepLine();
  const panel = $("ai-panel");
  panel.hidden = false;
  panel.classList.add("writing");
  const started = Date.now();
  // "usually about N s": the median of the last answers, from the server (web/timings.py).
  const usual = (meta && meta.ai_seconds) || 35;
  const tick = () => { $("ai-status").textContent = t("writing")(Math.round((Date.now() - started) / 1000), usual); };
  tick();
  aiTimer = setInterval(tick, 1000);
  renderAiText();
}

/** Writing finished (or failed with `error`): stop the timer, show the final text. */
function finishAi(error = null) {
  clearInterval(aiTimer); aiTimer = null; aiRunning = false;
  $("ai-panel").classList.remove("writing");
  if (error) { $("ai-text").replaceChildren(el("span", "muted", error)); return; }
  renderAiText();
  markAiPick();
}

function resetAi() {
  clearInterval(aiTimer); aiTimer = null; aiRefs = []; aiText = ""; aiSteps = []; aiLink = null; aiRunning = false;
  flow = {}; liveByUrl = {}; renderStepLine();
  $("ai-panel").hidden = true; $("ai-panel").classList.remove("writing"); $("ai-text").replaceChildren();
  document.querySelectorAll(".card.picked").forEach((c) => c.classList.remove("picked"));
  document.querySelectorAll(".badge").forEach((b) => b.remove());
}

/** The agent's steps as one line under the search box, filled in as each one ends:
    "Searched catalog: 14 found → Checked 5 prices live: 1 changed → Searched web: 3
    found → Picked". A step still running ends in "…". */
function renderStepLine() {
  const line = $("agent-steps");
  if (!flow.started) { line.hidden = true; line.textContent = ""; return; }
  const f = t("flow"), parts = [];
  if (flow.catalog) parts.push(f.catalog(flow.catalog.total));
  if (flow.live) parts.push(f.live(flow.live.results.length, flow.live.changed));
  else if (flow.catalog) parts.push(f.liveRunning(Math.min(5, flow.catalog.total)));
  for (const step of aiSteps) {  // the model's tool calls (and code's guardrail search)
    const d = step.done;
    if (step.name === "search_web") parts.push(!d ? f.webRunning : d.status === "ok" ? f.web(d.detail.count) : f.webNone);
    else if (step.name === "search_catalog" && d && d.status === "ok") parts.push(f.again(d.detail.shown));
    else if (step.name === "check_price" && d && d.status !== "refused") parts.push(f.price(d.detail.store || hostOf(step.args.url)));
  }
  if (flow.picked) parts.push(flow.fallback ? f.fallback : f.picked);
  else if (flow.live) parts.push(f.thinking);
  line.textContent = parts.join(" → ");
  line.hidden = !parts.length;
  const bubble = runningBubble();  // the chat shows the same steps under its question
  if (bubble && bubble.steps !== line.textContent) { bubble.steps = line.textContent; renderChat(); }
}

/** Mark the offers code checked live: "checked live just now" with the new price (and
    "was X ₾" when it changed), or "couldn't check live" (the catalog price stays). */
function applyLive() {
  document.querySelectorAll(".offer[data-url]").forEach((row) => {
    const live = liveByUrl[row.dataset.url];
    if (!live || row.querySelector(".tag.live")) return;
    const tags = row.querySelector(".tags");
    if (live.status !== "ok") { tags.append(el("span", "tag live failed", t("liveFailed"))); return; }
    tags.append(el("span", "tag live", t("liveNow")));
    const price = row.querySelector(".price");
    if (live.was !== null && live.was !== undefined) {
      // A changed price: the new one, with the catalog's crossed out.
      price.replaceChildren(el("span", "was", t("wasPrice")(money(live.was))), money(live.price));
      price.classList.add("changed");
    }
    if (live.in_stock === false) { row.classList.add("out"); tags.append(el("span", "tag out", t("outOfStock"))); }
  });
}

/** "pcshop.ge" from "https://www.pcshop.ge/shop/x" or the short form "pcshop.ge/shop/x". */
function hostOf(url) {
  return String(url || "").replace(/^https?:\/\//, "").replace(/^www\./, "").split("/")[0];
}

/** The AI's text with "[n]" turned into buttons that jump to card n, and the store name
    of the pick turned into a link to its product page. A number outside the list the AI
    was given is dropped: it could only point at a product we never showed. */
function renderAiText() {
  const box = $("ai-text");
  box.replaceChildren();
  const text = aiText.replace(/<think>[\s\S]*?<\/think>/g, "");
  // Only an http(s) link: a "javascript:" URL from a hostile page must never be clickable.
  const store = aiLink && /^https?:\/\//.test(aiLink.url) ? aiLink.store : null;
  const escaped = store ? store.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") : null;  // store as a regex literal
  const pattern = new RegExp(escaped ? `\\[(\\d+)\\]|${escaped}` : "\\[(\\d+)\\]", "g");
  let at = 0, linked = false;
  for (const match of text.matchAll(pattern)) {
    box.append(text.slice(at, match.index));
    at = match.index + match[0].length;
    if (match[1] === undefined) {  // the store name: a link the first time it appears
      if (linked) { box.append(match[0]); continue; }
      const link = el("a", "", match[0]);
      link.href = aiLink.url; link.target = "_blank"; link.rel = "noopener noreferrer";
      box.append(link);
      linked = true;
      continue;
    }
    const n = Number(match[1]);
    if (n >= 1 && n <= aiRefs.length && aiRefs[n - 1] && document.getElementById(aiRefs[n - 1])) {
      const cite = el("button", "cite", `[${n}]`);
      cite.type = "button";
      cite.addEventListener("click", () => {
        const card = document.getElementById(aiRefs[n - 1]);
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        card.focus({ preventScroll: true });
      });
      box.append(cite);
    }
  }
  box.append(text.slice(at));
}

/** Badge the first product the finished answer cites as the AI pick. */
function markAiPick() {
  document.querySelectorAll(".card.picked").forEach((c) => c.classList.remove("picked"));
  document.querySelectorAll(".badge").forEach((b) => b.remove());
  if (!aiText || $("ai-panel").classList.contains("writing")) return;
  for (const match of aiText.matchAll(/\[(\d+)\]/g)) {
    const n = Number(match[1]);
    const card = n >= 1 && n <= aiRefs.length && aiRefs[n - 1] ? document.getElementById(aiRefs[n - 1]) : null;
    if (card) {
      card.classList.add("picked");
      card.querySelector(".card-head").append(el("span", "badge", t("aiPickBadge")));
      return;
    }
  }
}

/** Hide/Show the AI panel body; remembered between visits. */
function updateAiToggle() {
  const open = $("ai-toggle").getAttribute("aria-expanded") === "true";
  $("ai-toggle").textContent = open ? t("hide") : t("show");
  $("ai-body").hidden = !open;
}

// ===== Chat with the agent, and the search history (the side panel) =====
/** A new conversation id (the server keeps each thread's memory: agent/graph.py MEMORY). */
function newThread() {
  return window.crypto && crypto.randomUUID ? crypto.randomUUID() : `t${Date.now()}${Math.random()}`;
}

/** The chat's agent bubble still waiting for its answer, or null. */
function runningBubble() {
  for (let i = chatLog.length - 1; i >= 0; i--) if (chatLog[i].role === "agent" && chatLog[i].running) return chatLog[i];
  return null;
}

/** What a stream tells the chat: the answer (or the failure) of its running bubble. */
function chatHooks() {
  return {
    done: (data) => finishBubble({ text: data.text, link: data.link }),
    error: () => finishBubble({ error: t("aiUnavailable") }),
  };
}

function finishBubble(result) {
  const bubble = runningBubble();
  if (!bubble) return;
  Object.assign(bubble, result, { running: false });
  renderChat();
}

/** The conversation: the user's messages on the right, the agent's on the left (its steps,
    then its answer without "[n]" citations, and a link to the store page). */
function renderChat() {
  const log = $("chat-log");
  if (!chatLog.length) { log.replaceChildren(el("li", "chat-empty muted", t("chatEmpty"))); return; }
  log.replaceChildren(...chatLog.map((b) => {
    const item = el("li", `bubble ${b.role}`);
    if (b.role === "user") { item.append(b.text); return item; }
    if (b.steps) item.append(el("p", "bubble-steps", b.steps));
    if (b.running) item.append(el("p", "bubble-text muted", t("agentWorking")));
    else if (b.error) item.append(el("p", "bubble-text failed", b.error));
    else {
      item.append(el("p", "bubble-text", (b.text || "").replace(/\[\d+\]\s*/g, "")));
      if (b.link && /^https?:\/\//.test(b.link.url)) {  // http(s) only, never "javascript:"
        const a = el("a", "bubble-link", t("openAt")(b.link.store));
        a.href = b.link.url; a.target = "_blank"; a.rel = "noopener noreferrer";
        item.append(a);
      }
    }
    return item;
  }));
  log.scrollTop = log.scrollHeight;
}

/** Send a chat message: it refines the conversation's last request on the server
    (agent/chat.py), the page shows the results for the merged request, and the agent's
    steps and answer arrive in the chat (and in the AI panel). */
function sendChat(event) {
  event.preventDefault();
  const text = $("chat-input").value.trim();
  if (!text || runningBubble()) return;  // one question at a time
  $("chat-input").value = "";
  if (!thread) thread = newThread();
  chatLog.push({ role: "user", text }, { role: "agent", running: true, steps: "" });
  renderChat();
  if (stream) { stream.close(); stream = null; }
  resetAi(); resetWeb();
  const params = currentParams();
  params.delete("q"); params.delete("page");
  params.set("thread", thread); params.set("message", text);
  openStream(`/api/chat?${params}`, {
    ...chatHooks(),
    // What is searched now: the page shows it (results only; this stream brings the AI).
    request: (data) => { $("q").value = data.text; search({ keepStream: true }); },
  });
}

/** Open or close the side panel, on the given tab. */
function setSide(open, tab = sideTab) {
  $("side").hidden = !open;
  $("side-open").setAttribute("aria-expanded", String(open));
  if (open) selectTab(tab);
}

function selectTab(tab) {
  sideTab = tab;
  for (const name of ["chat", "history"]) {
    $(`tab-${name}`).setAttribute("aria-selected", String(name === tab));
    $(`panel-${name}`).hidden = name !== tab;
  }
  if (tab === "history") loadHistory();
  else { renderChat(); $("chat-input").focus(); }
}

/** "5 minutes ago" in the UI language. */
function timeAgo(iso) {
  const seconds = (Date.now() - Date.parse(iso)) / 1000;
  const format = new Intl.RelativeTimeFormat(locale(), { numeric: "auto" });
  if (seconds < 60) return format.format(-Math.round(seconds), "second");
  if (seconds < 3600) return format.format(-Math.round(seconds / 60), "minute");
  if (seconds < 86400) return format.format(-Math.round(seconds / 3600), "hour");
  return format.format(-Math.round(seconds / 86400), "day");
}

/** The history list: each search (or chat message) with its time and the agent's answer;
    a click repeats it with its filters, × deletes it. */
async function loadHistory() {
  const list = $("history-list");
  let items;
  try {
    items = (await (await fetch("/api/history")).json()).items;
  } catch (e) {
    list.replaceChildren(el("li", "muted", t("serverDown")));
    return;
  }
  $("history-clear").hidden = !items.length;
  if (!items.length) { list.replaceChildren(el("li", "muted", t("historyEmpty"))); return; }
  list.replaceChildren(...items.map((item) => {
    const row = el("li", "history-item");
    const open = el("button", "history-open");
    open.type = "button";
    open.append(el("span", "history-query", item.kind === "chat" && item.message ? item.message : item.query));
    if (item.kind === "chat" && item.message && item.message !== item.query) open.append(el("span", "history-meta", t("searchedFor")(item.query)));
    open.append(el("span", "history-meta", timeAgo(item.created_at)));
    if (item.answer) open.append(el("span", "history-answer", item.answer.replace(/\[\d+\]\s*/g, "").slice(0, 160)));
    open.addEventListener("click", () => repeatSearch(item.params));
    const remove = el("button", "history-delete", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", t("deleteEntry"));
    remove.addEventListener("click", async () => {
      await fetch(`/api/history/${item.id}`, { method: "DELETE" });
      loadHistory();
    });
    row.append(open, remove);
    return row;
  }));
}

/** Run a history entry again, with the filters it had. */
function repeatSearch(paramString) {
  const params = new URLSearchParams(paramString);
  history.pushState(null, "", `?${params}`);
  formFromUrl(params);
  beginSearch();
}

async function clearHistory() {
  if (!window.confirm(t("clearConfirm"))) return;
  await fetch("/api/history", { method: "DELETE" });
  loadHistory();
}

// ===== "Know a store we're missing?" =====
async function suggestStore(event) {
  event.preventDefault();
  const domain = $("suggest-domain").value.trim();
  if (!domain) return;
  const status = $("suggest-status");
  let result;
  try {
    const response = await fetch("/api/suggest-store", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ domain }),
    });
    result = await response.json();
  } catch (e) {
    result = { status: "error" };
  }
  const message = t("suggestStatus")[result.status] || t("suggestStatus").error;
  status.textContent = message(result.domain || domain);
  status.classList.toggle("error", result.status === "invalid" || result.status === "error");
  if (result.status === "queued") $("suggest-domain").value = "";
}

// ===== Start =====
async function init() {
  // Language: remembered choice, else the browser's language.
  let saved = null;
  try { saved = localStorage.getItem("lang"); } catch (e) { /* private mode */ }
  const browserKa = (navigator.language || "").toLowerCase().startsWith("ka");
  try { if (localStorage.getItem("aiCollapsed") === "1") $("ai-toggle").setAttribute("aria-expanded", "false"); } catch (e) { /* ignore */ }

  // Fill the form from the address bar (a reload or a shared link repeats the search).
  const params = new URLSearchParams(location.search);
  formFromUrl(params);

  try {
    meta = await (await fetch("/api/meta")).json();
  } catch (e) {
    showMessage(TEXT.en.serverDown, true);
  }
  setLanguage(saved || (browserKa ? "ka" : "en"));
  if (meta) {
    $("chips").replaceChildren(...meta.examples.map((example) => {
      const chip = el("button", "chip", example);
      chip.type = "button";
      chip.addEventListener("click", () => { $("q").value = example; freshSearch(); });
      return chip;
    }));
  }

  // Events.
  $("search-form").addEventListener("submit", (e) => { e.preventDefault(); freshSearch(); });
  $("filters").addEventListener("change", () => search());
  // Enter in a price field submits the filter form: search instead of reloading the page.
  $("filters").addEventListener("submit", (e) => { e.preventDefault(); search(); });
  $("sort").addEventListener("change", () => search());
  $("clear-filters").addEventListener("click", () => {
    document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
    document.querySelectorAll('input[name="store"]').forEach((c) => { c.checked = false; });
    $("min-price").value = ""; $("max-price").value = ""; $("in-stock").checked = true;
    search();
  });
  $("filters-toggle").addEventListener("click", () => {
    const open = $("filters").classList.toggle("open");
    $("filters-toggle").setAttribute("aria-expanded", String(open));
  });
  document.querySelectorAll(".lang-switch button").forEach((b) => b.addEventListener("click", () => setLanguage(b.dataset.lang, true)));
  $("ai-toggle").addEventListener("click", () => {
    const open = $("ai-toggle").getAttribute("aria-expanded") !== "true";
    $("ai-toggle").setAttribute("aria-expanded", String(open));
    try { localStorage.setItem("aiCollapsed", open ? "0" : "1"); } catch (e) { /* ignore */ }
    updateAiToggle();
  });
  $("suggest-form").addEventListener("submit", suggestStore);

  // Back/forward: show the page that URL describes, without adding a new history entry.
  window.addEventListener("popstate", () => {
    const now = new URLSearchParams(location.search);
    const to = Math.max(1, parseInt(now.get("page"), 10) || 1);
    formFromUrl(now);
    page = 0;  // so search() sees a page change and scrolls to the results
    search({ to, fromHistory: true });
  });

  // Side panel: chat and history.
  $("side-open").addEventListener("click", () => setSide($("side").hidden));
  $("side-close").addEventListener("click", () => setSide(false));
  $("tab-chat").addEventListener("click", () => selectTab("chat"));
  $("tab-history").addEventListener("click", () => selectTab("history"));
  $("chat-form").addEventListener("submit", sendChat);
  $("chat-input").addEventListener("keydown", (e) => {  // Enter sends, Shift+Enter is a new line
    if (e.key === "Enter" && !e.shiftKey) sendChat(e);
  });
  $("chat-new").addEventListener("click", () => { thread = null; chatLog = []; renderChat(); $("chat-input").focus(); });
  $("history-clear").addEventListener("click", clearHistory);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("side").hidden) setSide(false); });

  // Always show something: the URL's search, or the whole catalog to browse.
  search({ to: page, fromHistory: true });
}

document.addEventListener("DOMContentLoaded", init);
