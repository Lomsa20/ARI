/*
  Parts finder page logic (docs/redesign-spec.md). Plain JavaScript, no build step.

  Three screens in one page; the address decides which (show()):
    Home     /              big search and examples; nothing is loaded
    Results  /?q=...        GET /api/search (rows at once), then GET /api/stream: the AI
                            agent's steps as server-sent events, ending in its pick
                            (agent/graph.py on the server); the refine chat continues it
                            through GET /api/chat
    Browse   /browse?q=...  GET /api/search only: plain search and filters, no LLM call
  Moving between screens uses history.pushState, so back/forward and reloads work; a new
  search closes the previous stream, which also stops the model on the server.

  Safety: every text from the server (product names, store data, the agent's answer) goes
  into the page with textContent, never innerHTML, so it can't inject markup. Links from
  the server must be http(s) URLs, never "javascript:".

  Pipeline position: scrape -> catalog -> search -> [user interface]. Served by
  src/higgs_agent/web/app.py.
*/
"use strict";

// ===== Texts in both languages =====
const TEXT = {
  en: {
    title: "Parts finder", skip: "Skip to content", searchLabel: "What do you need?", search: "Search",
    searchShort: "Search parts", homePlaceholder: "e.g. Arduino starter kit under 80 GEL",
    eyebrow: "Georgian tech stores · one search", heroLine1: "Describe the part.", heroLine2: "Get one clear pick.",
    heroSub: "The agent searches the catalog, checks prices live on the store page, and goes to the web when the catalog falls short.",
    helper: "Type in English or ქართულად. “Under 1500” is read as a budget: you get the best quality within it, not just the cheapest.",
    try: "Try",
    step1Title: "Describe it your way", step1Text: "Name, budget, what it’s for. Broken spelling and mixed languages are fine.",
    step2Title: "The agent does the legwork", step2Text: "Catalog first, live price checks next, the web only when needed. Every step is shown.",
    step3Title: "One pick, with the why", step3Text: "Price, store and the reason it fits — then refine in chat: “cheaper?”, “only MSI”.",
    browseCatalog: "Browse catalog", askAgent: "Ask the agent", history: "History", navLabel: "Main", language: "Language",
    browseTitle: "Browse the catalog", browseSub: "Plain search and filters — instant, no agent in the loop.",
    notSure: "Not sure which fits?",
    filters: "Filters", reset: "Reset", close: "Close", category: "Category", all: "All", priceRange: "Price, ₾",
    minPrice: "Lowest price", maxPrice: "Highest price", from: "from", to: "to", store: "Store",
    liveOnly: "Only prices checked live", inStockOnly: "In stock only", showResults: "Show results",
    sortBy: "Sort by", relevance: "Best match", relevanceBrowse: "Relevance", priceLowHigh: "Price: low to high",
    priceHighLow: "Price: high to low", newest: "Newest", mostStores: "Most stores",
    layout: "Layout", gridView: "Grid", listView: "List",
    fromWeb: "From the web (not verified)",
    refineTab: "Refine", newChat: "New chat", chatHelp: "Tell the agent more and it refines this search.",
    chatLabel: "Refine chat", chatPlaceholder: "Add details — budget, brand, what it’s for…", send: "Send",
    clearHistory: "Clear history",
    footer: "Prices come from the stores’ pages. A green dot means the price was checked live just now; a hollow ring means it is the catalog price from the last scrape. Always confirm on the store’s site before buying.",
    suggestTitle: "Know a store we’re missing?",
    suggestHelp: "Tell us its website. We check that it allows automated access and lists prices in GEL before adding it.",
    suggestLabel: "Store website", suggest: "Suggest",
    matches: (n, top) => (top ? `Top ${number(n)} matches` : n === 1 ? "1 match" : `${number(n)} matches`),
    resultsFor: (n, q) => `${number(n)} ${n === 1 ? "result" : "results"} for “${q}”`,
    products: (n) => (n === 1 ? "1 product" : `${number(n)} products`),
    showing: (a, b, n) => `Showing ${a}–${b} of ${number(n)}`,
    showingOf: (b, n) => `Showing ${number(b)} of ${number(n)}`,
    loadMore: "Load more", showMore: (n) => `Show ${number(n)} more`,
    moreOptions: (n) => `Show ${n} more`, fewerOptions: "Show fewer",
    searching: "Searching…", didYouMean: "Did you mean",
    over_budget: (p) => `Nothing under ${money(p.max)}. The cheapest matches cost from ${money(p.cheapest)}.`,
    outside_filters: "Nothing in the chosen categories or stores. These are from the others.",
    out_of_stock: "Only out-of-stock matches were found.",
    closest: "No exact match. These are the closest products.",
    none: (q) => (q ? `Nothing found for “${q}”` : "Nothing found with these filters"),
    tips: ["Use fewer or shorter words.", "Check the spelling or try the model number.", "Remove the price limit or other filters."],
    browseInstead: "Or browse a category:",
    serverDown: "The server isn’t answering. Is ./run.sh web still running?",
    outOfStock: "Out of stock", cheapest: "cheapest",
    pickTag: "Agent’s pick", altTag: { value: "Best value", cheaper: "Cheaper option" },
    moreStores: (n) => `+${n} more ${n === 1 ? "store" : "stores"}`, hideStores: "Hide other stores",
    open: "Open", openName: (name, store) => ` ${name} at ${store} (opens in a new tab)`,
    openAt: (store) => `Open at ${store}`,
    liveNow: "Live price · just now", liveWas: (p) => `was ${p}`,
    liveFailed: "Couldn’t verify live — catalog price", catalogPrice: "catalog price",
    webPrice: "from the web · not verified", checked: (when) => `Price checked ${when}`,
    pickLabel: "Agent’s pick", model: (m) => `${m} · running locally`,
    working: (s, usual) => `Working… ${s} s · usually about ${usual} s on this computer`,
    stepsHow: (n) => `${n} ${n === 1 ? "step" : "steps"} · how?`,
    why: "Why this one?",
    compare: { value: "Compare with the best value", cheaper: "Compare with the cheaper one" },
    altLabel: { value: "Best value:", cheaper: "Cheaper option:" },
    pickLive: "Price checked live · just now", pickLiveOut: "Checked live · now out of stock",
    pickCatalog: "catalog price (not checked live)",
    reasons: {
      best_match: "The best match for your request.", cheapest: "The cheapest option that fits.",
      only_in_stock: "The only one in stock.", exact_part: "The exact part you asked for.",
      most_stores: (n) => `Sold by the most stores (${n}); this is the lowest price.`,
      budget: "The best within your budget.", budgetPerf: "The highest performance score within your budget.",
      budgetSpec: (spec, detail) => `The best within your budget, decided by ${spec}${detail ? `: ${detail}` : ""}.`,
      budgetCheapest: "The cheapest option.",
      over: (d) => `Nothing fits the budget; this is the cheapest option, ${d} over.`,
      web: "From a web search, not verified.",
    },
    aiUnavailable: "AI pick unavailable. Start Ollama (ollama serve) and check that qwen3:8b is pulled.",
    // The agent's steps (pick card and chat), filled in as each one ends.
    flow: {
      catalogRunning: "Searching the catalog…",
      catalog: (n) => `Catalog · ${number(n)} found`,
      liveRunning: (n) => `Checking ${n} prices live…`,
      live: (n, c) => `${n} prices checked live · ${c} changed`,
      webRunning: "Searching the web…",
      web: (n) => `Web · ${n} found`,
      webNone: "Web · nothing usable",
      again: (n) => `Catalog again · ${n} found`,
      price: (store) => `Store price · ${store}`,
      thinking: "Thinking…",
      picked: "Picked",
      fallback: "Picked (simple pick: the AI took too long)",
    },
    chatEmpty: "Search for something, then add details here — “cheaper?”, “only MSI”, “under 1500”.",
    agentWorking: "Working…", stopped: "Stopped: the search changed.",
    conversation: (n) => `Show conversation (${n})`,
    quick: { cheaper: "Cheaper?", under: (x) => `Under ${x} ₾`, only: (brand) => `Only ${brand}` },
    liveOnlyEmpty: "No prices checked live in this list yet.",
    historyEmpty: "No searches yet.", clearConfirm: "Delete the whole search history?",
    deleteEntry: "Delete this entry", searchedFor: (q) => `Searched: ${q}`,
    webSearching: "Searching Georgian stores on the web…",
    webUnavailable: (r) => `Web search unavailable (${r}).`,
    suggestStatus: {
      queued: (d) => `Thanks! ${d} is queued. We check robots.txt, bot protection and product data before adding it.`,
      known: (d) => `${d} is already in our store list.`,
      already_queued: (d) => `${d} is already waiting to be checked.`,
      invalid: () => "That doesn’t look like a website address. Example: newshop.ge",
      error: () => "Couldn’t send it. Is the server still running?",
    },
  },
  ka: {
    title: "ნაწილების მძებნელი", skip: "შიგთავსზე გადასვლა", searchLabel: "რას ეძებთ?", search: "ძიება",
    searchShort: "ნაწილების ძიება", homePlaceholder: "მაგ.: Arduino-ს ნაკრები 80 ლარამდე",
    eyebrow: "ქართული ტექნიკის მაღაზიები · ერთი ძიება", heroLine1: "აღწერეთ ნაწილი.", heroLine2: "მიიღეთ ერთი მკაფიო არჩევანი.",
    heroSub: "აგენტი ეძებს კატალოგში, ფასებს პირდაპირ მაღაზიის გვერდზე ამოწმებს და ინტერნეტს მაშინ მიმართავს, როცა კატალოგი არ კმარა.",
    helper: "წერეთ ქართულად ან ინგლისურად. „1500-მდე“ ბიუჯეტად იკითხება: მიიღებთ საუკეთესო ხარისხს ამ ფარგლებში და არა უბრალოდ ყველაზე იაფს.",
    try: "სცადეთ",
    step1Title: "აღწერეთ თქვენებურად", step1Text: "სახელი, ბიუჯეტი, დანიშნულება. შეცდომები და შერეული ენები პრობლემა არ არის.",
    step2Title: "აგენტი თავად ეძებს", step2Text: "ჯერ კატალოგი, მერე ფასების პირდაპირ შემოწმება, ინტერნეტი მხოლოდ საჭიროებისას. ყველა ნაბიჯი ჩანს.",
    step3Title: "ერთი არჩევანი, მიზეზით", step3Text: "ფასი, მაღაზია და რატომ შეესაბამება — შემდეგ დააზუსტეთ ჩატში: „უფრო იაფი?“, „მხოლოდ MSI“.",
    browseCatalog: "კატალოგი", askAgent: "ჰკითხეთ აგენტს", history: "ისტორია", navLabel: "მთავარი მენიუ", language: "ენა",
    browseTitle: "კატალოგის დათვალიერება", browseSub: "უბრალო ძიება და ფილტრები — მყისიერად, აგენტის გარეშე.",
    notSure: "არ იცით, რომელი შეესაბამება?",
    filters: "ფილტრები", reset: "გასუფთავება", close: "დახურვა", category: "კატეგორია", all: "ყველა", priceRange: "ფასი, ₾",
    minPrice: "მინიმალური ფასი", maxPrice: "მაქსიმალური ფასი", from: "დან", to: "მდე", store: "მაღაზია",
    liveOnly: "მხოლოდ პირდაპირ შემოწმებული ფასები", inStockOnly: "მხოლოდ მარაგში", showResults: "შედეგების ჩვენება",
    sortBy: "დალაგება", relevance: "საუკეთესო დამთხვევა", relevanceBrowse: "შესაბამისობით", priceLowHigh: "ფასი: ზრდადობით",
    priceHighLow: "ფასი: კლებადობით", newest: "უახლესი", mostStores: "მაღაზიების რაოდენობით",
    layout: "განლაგება", gridView: "ბადე", listView: "სია",
    fromWeb: "ინტერნეტიდან (გადაუმოწმებელი)",
    refineTab: "დაზუსტება", newChat: "ახალი ჩატი", chatHelp: "უთხარით აგენტს მეტი და ის ამ ძიებას დააზუსტებს.",
    chatLabel: "ჩატი აგენტთან", chatPlaceholder: "დაამატეთ დეტალები — ბიუჯეტი, ბრენდი, დანიშნულება…", send: "გაგზავნა",
    clearHistory: "ისტორიის გასუფთავება",
    footer: "ფასები მაღაზიების გვერდებიდანაა. მწვანე წერტილი ნიშნავს, რომ ფასი ახლახან პირდაპირ შემოწმდა; ცარიელი რგოლი — კატალოგის ფასია ბოლო განახლებიდან. ყიდვამდე გადაამოწმეთ მაღაზიის საიტზე.",
    suggestTitle: "იცით მაღაზია, რომელიც აქ არ არის?",
    suggestHelp: "მოგვწერეთ მისი ვებგვერდი. დამატებამდე ვამოწმებთ, რომ ავტომატურ წვდომას იძლევა და ფასები ლარშია.",
    suggestLabel: "მაღაზიის ვებგვერდი", suggest: "გაგზავნა",
    matches: (n, top) => (top ? `საუკეთესო ${number(n)} შედეგი` : `${number(n)} შედეგი`),
    resultsFor: (n, q) => `${number(n)} შედეგი: „${q}“`,
    products: (n) => `${number(n)} პროდუქტი`,
    showing: (a, b, n) => `ნაჩვენებია ${a}–${b}, სულ ${number(n)}`,
    showingOf: (b, n) => `ნაჩვენებია ${number(b)}, სულ ${number(n)}`,
    loadMore: "მეტის ჩატვირთვა", showMore: (n) => `კიდევ ${number(n)}-ის ჩვენება`,
    moreOptions: (n) => `კიდევ ${n}`, fewerOptions: "ნაკლების ჩვენება",
    searching: "ძიება…", didYouMean: "ხომ არ გულისხმობდით",
    over_budget: (p) => `${money(p.max)}-მდე ვერაფერი მოიძებნა. ყველაზე იაფი შესაბამისი პროდუქტი ${money(p.cheapest)}-დან იწყება.`,
    outside_filters: "არჩეულ კატეგორიებსა და მაღაზიებში ვერაფერი მოიძებნა. ეს შედეგები სხვებიდანაა.",
    out_of_stock: "მოიძებნა მხოლოდ მარაგში არმყოფი პროდუქტები.",
    closest: "ზუსტი დამთხვევა ვერ მოიძებნა. ეს ყველაზე ახლო პროდუქტებია.",
    none: (q) => (q ? `„${q}“ ვერ მოიძებნა` : "ამ ფილტრებით ვერაფერი მოიძებნა"),
    tips: ["გამოიყენეთ ნაკლები ან მოკლე სიტყვები.", "შეამოწმეთ მართლწერა ან სცადეთ მოდელის კოდი.", "მოხსენით ფასის ლიმიტი ან სხვა ფილტრები."],
    browseInstead: "ან დაათვალიერეთ კატეგორია:",
    serverDown: "სერვერი არ პასუხობს. ./run.sh web ისევ მუშაობს?",
    outOfStock: "არ არის მარაგში", cheapest: "ყველაზე იაფი",
    pickTag: "აგენტის არჩევანი", altTag: { value: "საუკეთესო ფასი/ხარისხი", cheaper: "უფრო იაფი ვარიანტი" },
    moreStores: (n) => `+${n} მაღაზია`, hideStores: "სხვა მაღაზიების დამალვა",
    open: "გახსნა", openName: (name, store) => ` ${name}, ${store} (ახალ ჩანართში)`,
    openAt: (store) => `გახსნა: ${store}`,
    liveNow: "პირდაპირი ფასი · ახლახან", liveWas: (p) => `იყო ${p}`,
    liveFailed: "პირდაპირ ვერ შემოწმდა — კატალოგის ფასი", catalogPrice: "კატალოგის ფასი",
    webPrice: "ინტერნეტიდან · გადაუმოწმებელი", checked: (when) => `ფასი შემოწმდა: ${when}`,
    pickLabel: "აგენტის არჩევანი", model: (m) => `${m} · ამ კომპიუტერზე`,
    working: (s, usual) => `მუშაობს… ${s} წმ · ამ კომპიუტერზე ჩვეულებრივ დაახლოებით ${usual} წმ`,
    stepsHow: (n) => `${n} ნაბიჯი · როგორ?`,
    why: "რატომ ეს?",
    compare: { value: "შედარება საუკეთესო ფასი/ხარისხთან", cheaper: "შედარება უფრო იაფთან" },
    altLabel: { value: "საუკეთესო ფასი/ხარისხი:", cheaper: "უფრო იაფი ვარიანტი:" },
    pickLive: "ფასი პირდაპირ შემოწმდა · ახლახან", pickLiveOut: "პირდაპირ შემოწმდა · ახლა მარაგში არ არის",
    pickCatalog: "კატალოგის ფასი (პირდაპირ არ შემოწმებულა)",
    reasons: {
      best_match: "ყველაზე კარგად შეესაბამება თქვენს მოთხოვნას.", cheapest: "ყველაზე იაფი შესაფერისი ვარიანტი.",
      only_in_stock: "ერთადერთი, რომელიც მარაგშია.", exact_part: "ზუსტად ის ნაწილი, რომელიც მოითხოვეთ.",
      most_stores: (n) => `ყველაზე მეტ მაღაზიაში იყიდება (${n}); ეს ყველაზე დაბალი ფასია.`,
      budget: "საუკეთესო თქვენს ბიუჯეტში.", budgetPerf: "ყველაზე მაღალი წარმადობის ქულა თქვენს ბიუჯეტში.",
      budgetSpec: (spec, detail) => `საუკეთესო თქვენს ბიუჯეტში; გადამწყვეტი იყო ${spec}${detail ? `: ${detail}` : ""}.`,
      budgetCheapest: "ყველაზე იაფი ვარიანტი.",
      over: (d) => `ბიუჯეტში ვერაფერი ჯდება; ეს ყველაზე იაფი ვარიანტია, ${d}-ით მეტი.`,
      web: "ინტერნეტ-ძიების შედეგია, გადაუმოწმებელი.",
    },
    aiUnavailable: "AI რჩევა მიუწვდომელია. ჩართეთ Ollama (ollama serve) და შეამოწმეთ, რომ qwen3:8b ჩამოტვირთულია.",
    flow: {
      catalogRunning: "კატალოგში ძიება…",
      catalog: (n) => `კატალოგი · ნაპოვნია ${number(n)}`,
      liveRunning: (n) => `${n} ფასის პირდაპირ შემოწმება…`,
      live: (n, c) => `${n} ფასი შემოწმდა · შეიცვალა ${c}`,
      webRunning: "ინტერნეტით ძიება…",
      web: (n) => `ინტერნეტი · ნაპოვნია ${n}`,
      webNone: "ინტერნეტი · გამოსადეგი ვერაფერი",
      again: (n) => `კატალოგი ხელახლა · ნაპოვნია ${n}`,
      price: (store) => `ფასი მაღაზიაში · ${store}`,
      thinking: "ფიქრობს…",
      picked: "არჩეულია",
      fallback: "არჩეულია (მარტივი არჩევანი: AI-მ ძალიან დიდხანს იფიქრა)",
    },
    chatEmpty: "მოძებნეთ რამე და აქ დაამატეთ დეტალები — „უფრო იაფი?“, „მხოლოდ MSI“, „1500-მდე“.",
    agentWorking: "მუშაობს…", stopped: "შეწყდა: ძიება შეიცვალა.",
    conversation: (n) => `საუბრის ჩვენება (${n})`,
    quick: { cheaper: "უფრო იაფი?", under: (x) => `${x} ლარამდე`, only: (brand) => `მხოლოდ ${brand}` },
    liveOnlyEmpty: "ამ სიაში ჯერ არცერთი ფასი არ შემოწმებულა პირდაპირ.",
    historyEmpty: "ჯერ არაფერი მოგიძებნიათ.", clearConfirm: "წავშალოთ მთელი ძიების ისტორია?",
    deleteEntry: "ამ ჩანაწერის წაშლა", searchedFor: (q) => `მოიძებნა: ${q}`,
    webSearching: "ქართულ მაღაზიებში ძიება ინტერნეტით…",
    webUnavailable: (r) => `ინტერნეტით ძიება ვერ მოხერხდა (${r}).`,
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
// What the budget rule compared (search/budget.py), in Georgian (the English is the key).
const SPEC_KA = { resolution: "გარჩევადობა", "refresh rate": "განახლების სიხშირე", panel: "პანელის ტიპი",
  capacity: "მოცულობა", speed: "სიჩქარე", performance: "წარმადობა" };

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

const PAGE_TOP = 5;  // Results: categories and stores listed before "Show N more"

// ===== State =====
let lang = "en";            // UI language: "en" or "ka"
let meta = null;            // /api/meta: categories, stores, examples, model, ai_seconds
let view = "home";          // the screen shown: home / results / browse
let last = null;            // the last /api/search answer (its first page)
let cards = [];             // every card loaded so far (Load more appends)
let page = 1;               // the last page loaded
let searchSeq = 0;          // numbers each search, so a late answer to an old one is ignored
let web = null;             // the web results: {status: "running"|"ok"|"unavailable", cards, reason}
let stream = null;          // the open EventSource (closing it stops the model on the server)
let ai = idleAi();          // the agent's run: see idleAi()
let flow = {};              // code's own steps: {started, catalog, live, fallback, picked}
let toolSteps = [];         // the model's tool calls: {n, name, args, by, done: tool_done data or null}
let liveByUrl = {};         // offer URL -> its live check {price, in_stock, was, status}
let expanded = new Set();   // card ids whose other stores are shown
let layout = "grid";        // Browse: "grid" or "list" (remembered)
let showAll = { categories: false, stores: false };  // "Show N more" opened
let pickOpen = false;       // phone: the pick card's steps (and why) unfolded
let whyOpen = false;        // the pick card's "Why this one?" opened
let thread = null;          // the chat conversation (the server remembers it by this id)
let chatLog = [];           // chat messages: {role, text, steps, link, running, error}
let chatTab = "refine";     // the chat column's tab: refine / history
let aiTimer = null;         // interval updating "Working… 12 s"
let lastFocus = null;       // the element to focus again when a sheet or drawer closes

/** The agent's run before it starts: state idle / running / done / error. */
function idleAi() {
  return { state: "idle", started: 0, text: "", pick: null, link: null };
}

const $ = (id) => document.getElementById(id);
const t = (key) => TEXT[lang][key];
const locale = () => (lang === "ka" ? "ka-GE" : "en-GB");
const phone = () => window.matchMedia("(max-width: 639.98px)").matches;
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// ===== Small helpers =====
/** A count as "2,832" (or the Georgian number format). */
function number(value) { return new Intl.NumberFormat(locale()).format(value); }

/** A price as "1,599.00 ₾": always two decimals (mono in the page); "?" when unknown. */
function money(value) {
  if (value === null || value === undefined) return "?";
  const format = new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${format.format(value)} ₾`;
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

/** An icon from the sprite in index.html (decorative: hidden from screen readers). */
function icon(name, className = "icon") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

/** Mark Georgian text with lang="ka" when the page is in English (the spec's rule: screen
    readers switch voice, and :lang(ka) gets its taller line height). */
function markLang(node, text) {
  if (lang === "en" && /[Ⴀ-ჿᲐ-Ჿ]/.test(text || "")) node.lang = "ka";
  return node;
}

/** A link to a store page in a new tab; only http(s), so a hostile "javascript:" URL from
    a scraped page can never become clickable. */
function storeLink(node, url) {
  if (/^https?:\/\//.test(url || "")) {
    node.href = url;
    node.target = "_blank";
    node.rel = "noopener noreferrer";
  }
  return node;
}

/** "pcshop.ge" from "https://www.pcshop.ge/shop/x" or the short form "pcshop.ge/shop/x". */
function hostOf(url) {
  return String(url || "").replace(/^https?:\/\//, "").replace(/^www\./, "").split("/")[0];
}

/** The answer without "[n]" citations (the pick card and chat show the product itself). */
function plain(text) { return String(text || "").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/\[\d+\]\s*/g, ""); }

// ===== Screens and the address bar =====
/** Which screen the address asks for: /browse, / with a query (Results), else Home. */
function viewFromUrl() {
  const path = location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/browse") return "browse";
  return new URLSearchParams(location.search).get("q") ? "results" : "home";
}

/** Go to another address inside the page (no reload) and show its screen. fresh: a search
    the user asked for (it goes into the history and starts a new chat). */
function navigate(url, { fresh = false } = {}) {
  history.pushState(null, "", url);
  show({ fresh });
}

/** Show the screen the address describes (first load, navigate, back/forward). */
function show({ fresh = false } = {}) {
  // An old link "/?category=x" (the landing page used to browse): now that is Browse.
  let params = new URLSearchParams(location.search);
  if (viewFromUrl() === "home" && [...params.keys()].length) {
    history.replaceState(null, "", `/browse?${params}`);
    params = new URLSearchParams(location.search);
  }
  view = viewFromUrl();
  document.body.dataset.view = view;
  closeOverlays(false);
  formFromUrl(params);
  updateLinks();
  document.title = view === "browse" ? `${t("browseTitle")} · ${t("title")}`
    : view === "results" ? `${params.get("q")} · ${t("title")}` : t("title");
  if (view === "home") {
    stopAgent();
    resetAi();
    $("home-q").value = "";
    return;
  }
  // Results: every visit starts a conversation whose first turn is this search.
  if (view === "results") beginConversation(params.get("q"));
  runSearch({ fresh, agent: view === "results" });
}

/** The current search as URL parameters (what the address bar and /api/search get). */
function currentParams() {
  const params = new URLSearchParams();
  const q = $("hq").value.trim();
  if (q) params.set("q", q);
  const cat = document.querySelector('input[name="category"]:checked');
  if (cat && cat.value) params.append("category", cat.value);
  document.querySelectorAll('input[name="store"]:checked').forEach((s) => params.append("store", s.value));
  if ($("min-price").value) params.set("min_price", $("min-price").value);
  if ($("max-price").value) params.set("max_price", $("max-price").value);
  if (!$("in-stock").checked) params.set("in_stock", "false");
  if ($("sort").value !== defaultSort(q)) params.set("sort", $("sort").value);
  return params;
}

/** The order a search starts with: the ranking for words, most stores for browsing. */
function defaultSort(q) { return q ? "relevance" : "stores"; }

/** The address for these parameters on the current screen. */
function urlFor(params) {
  const base = view === "browse" ? "/browse" : "/";
  return params.toString() ? `${base}?${params}` : base;
}

/** Fill the search form from the address (first load, back/forward). Category and stores
    are read from the address by renderFilters. */
function formFromUrl(params) {
  $("hq").value = params.get("q") || "";
  $("min-price").value = params.get("min_price") || "";
  $("max-price").value = params.get("max_price") || "";
  $("in-stock").checked = params.get("in_stock") !== "false";
  $("live-only").checked = false;
  const sorts = ["relevance", "price", "price_desc", "newest", "stores"];
  $("sort").value = sorts.includes(params.get("sort")) ? params.get("sort") : defaultSort(params.get("q"));
  updateSortOptions();
  if (meta) renderFilters(params);
}

/** Without a query there is nothing to be relevant to: hide "Best match" ("Relevance" on
    Browse). Hidden + disabled, because some browsers ignore hidden on <option>. */
function updateSortOptions() {
  const relevance = $("sort").querySelector('option[value="relevance"]');
  relevance.textContent = view === "browse" ? t("relevanceBrowse") : t("relevance");
  const noQuery = !$("hq").value.trim();
  relevance.hidden = relevance.disabled = noQuery;
  if (noQuery && $("sort").value === "relevance") $("sort").value = "stores";
}

/** Point the cross-screen links at the same search: "Browse catalog" from Results keeps
    the query, "Ask the agent" from Browse asks about it (real hrefs, so a middle click
    opens them in a new tab). */
function updateLinks() {
  const params = new URLSearchParams(location.search);
  params.delete("sort");
  const q = params.get("q");
  $("nav-browse").href = view === "results" && q ? `/browse?${params}` : "/browse";
  const ask = q ? `/?${params}` : "/";
  $("nav-ask").href = ask;
  $("ask-agent").href = ask;
}

// ===== Language =====
/** Switch the UI language: static texts, then everything drawn from data again.
    remember=true (a click on ქარ/EN) saves the choice; the automatic first one is not. */
function setLanguage(next, remember = false) {
  lang = next;
  if (remember) {
    try { localStorage.setItem("lang", lang); } catch (e) { /* private mode: not remembered */ }
  }
  document.documentElement.lang = lang;
  document.querySelectorAll("[data-i18n]").forEach((node) => { node.textContent = t(node.dataset.i18n); });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((node) => { node.placeholder = t(node.dataset.i18nPlaceholder); });
  document.querySelectorAll("[data-i18n-aria]").forEach((node) => { node.setAttribute("aria-label", t(node.dataset.i18nAria)); });
  document.querySelectorAll(".lang-toggle button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === lang)));
  document.title = view === "home" ? t("title") : document.title;
  updateSortOptions();
  renderHomeChips();
  if (meta && view !== "home") renderFilters();
  if (last) renderResults();
  renderWeb();
  renderPick();
  renderChat();
  renderQuick();
  if (chatTab === "history" && view === "results") loadHistory("history-list", "history-clear");
  if (!$("history-drawer").hidden) loadHistory("drawer-list", "drawer-clear");
}

// ===== Search =====
/** Run the current search: page 1 of the catalog results now, then (Results only) the
    agent's stream. keepStream: a chat turn's stream is already running and brings the
    agent's answer for this search, so don't restart the agent. Side effects: network
    requests; the address bar shows the search (replaceState: no new history entry). */
async function runSearch({ fresh = false, agent = false, keepStream = false } = {}) {
  const seq = ++searchSeq;
  const params = currentParams();
  history.replaceState(null, "", urlFor(params));
  updateLinks();
  if (!keepStream) {
    stopAgent(!(agent && params.has("q")));  // asking the agent again: it answers the chat
    resetAi();
    resetWeb();
  }
  cards = []; page = 1; expanded = new Set();
  $("result-count").textContent = t("searching");
  $("results").setAttribute("aria-busy", "true");
  let data;
  try {
    data = await fetchPage(params, 1, fresh && params.has("q"));
  } catch (e) {
    if (seq !== searchSeq) return;
    last = null;
    $("rows").replaceChildren(); $("more").hidden = true; $("empty").hidden = true;
    $("result-count").textContent = "";
    showMessage(t("serverDown"), true);
    return;
  } finally {
    if (seq === searchSeq) $("results").removeAttribute("aria-busy");
  }
  if (seq !== searchSeq) return;  // a newer search started meanwhile: its answer wins
  last = data;
  cards = data.cards;
  page = data.page;
  renderFilters();
  renderResults();
  // The agent belongs to Results with words; a new search passes its thread and history
  // row, so the answer lands in the chat and in the history.
  if (agent && params.has("q") && !keepStream) {
    const streamParams = new URLSearchParams(params);
    streamParams.set("thread", thread);
    if (data.history_id) streamParams.set("history_id", String(data.history_id));
    openStream(`/api/stream?${streamParams}`, chatHooks());
  }
}

/** GET one page of /api/search. record=true: a search the user typed (or a chip, or a
    history entry) goes into the search history. */
async function fetchPage(params, n, record = false) {
  const query = new URLSearchParams(params);
  if (n > 1) query.set("page", String(n));
  if (record) query.set("record", "true");
  const response = await fetch(`/api/search?${query}`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

/** "Load more": the next page, added under the rows already shown. Keyboard users land
    on the first new row. */
async function loadMore() {
  const seq = searchSeq;
  const button = $("load-more");
  button.disabled = true;
  let data;
  try {
    data = await fetchPage(currentParams(), page + 1);
  } catch (e) {
    showMessage(t("serverDown"), true);
    return;
  } finally {
    button.disabled = false;
  }
  if (seq !== searchSeq) return;  // the search changed while this page loaded
  const known = new Set(cards.map((c) => c.id));
  const added = data.cards.filter((c) => !known.has(c.id));
  cards = cards.concat(added);
  page = data.page;
  Object.assign(last, { total: data.total, pages: data.pages, top: data.top, page: data.page });
  renderResults();
  if (added.length) {
    const row = $(added[0].id);
    if (row) row.focus({ preventScroll: true });
  }
}

/** A new search typed in a search box (or a chip, or "Did you mean"): start fresh. The
    category goes back to "All" (a category chosen earlier hid every HDMI cable from a
    later "HDMI კაბელი" search); price, stores and sort stay. Home and Results ask the
    agent; Browse stays on Browse. */
function freshSearch(q) {
  q = q.trim();
  if (!q) return;
  const target = view === "browse" ? "browse" : "results";
  $("hq").value = q;
  document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
  const params = view === "home" ? new URLSearchParams({ q }) : currentParams();
  params.delete("category");
  params.set("q", q);
  if (params.get("sort") === "stores") params.delete("sort");  // a new query starts from the ranking
  navigate(`${target === "browse" ? "/browse" : "/"}?${params}`, { fresh: true });
}

/** One line under the match count; error=true makes it red. */
function showMessage(text, error = false) {
  $("message").textContent = text || "";
  $("message").classList.toggle("error", error);
  $("message").hidden = !text;
}

// ===== Filters =====
/** Category radios and store checkboxes with counts. Categories count this query's cards
    when the search says so (category_counts), else the catalog's (/api/meta). Results
    lists the 5 largest, then "Show N more"; Browse lists them all. */
function renderFilters(params = new URLSearchParams(location.search)) {
  if (!meta) return;
  const chosen = params.get("category") || "";
  const counts = last && last.category_counts && view !== "home" ? last.category_counts : meta.categories;
  let options = counts.map((c) => ({ key: c.key, count: c.count }));
  if (chosen && !options.some((c) => c.key === chosen)) options.push({ key: chosen, count: 0 });
  if (view === "results") options.sort((a, b) => b.count - a.count);
  const limit = view === "results" && !showAll.categories ? PAGE_TOP : options.length;
  // The chosen category always stays visible, even when it is outside the top 5.
  const visible = options.filter((c, i) => i < limit || c.key === chosen);
  const box = $("category-options");
  box.replaceChildren(categoryOption("", null, chosen), ...visible.map((c) => categoryOption(c.key, c.count, chosen)));
  moreButton($("more-categories"), options.length - limit, showAll.categories);

  const chosenStores = params.getAll("store");
  const stores = meta.stores;
  const storeLimit = showAll.stores ? stores.length : PAGE_TOP;
  const shownStores = stores.filter((s, i) => i < storeLimit || chosenStores.includes(s.domain));
  $("store-options").replaceChildren(...shownStores.map((s) => {
    const label = el("label", "option");
    const input = el("input");
    input.type = "checkbox"; input.name = "store"; input.value = s.domain;
    input.checked = chosenStores.includes(s.domain);
    label.append(input, el("span", "name", s.domain), el("span", "count", number(s.count)));
    return label;
  }));
  moreButton($("more-stores"), stores.length - storeLimit, showAll.stores);
}

/** One category radio row (44px; the chosen row gets the accent tint). */
function categoryOption(key, count, chosen) {
  const label = el("label", "option" + (key === chosen ? " selected" : ""));
  const input = el("input");
  input.type = "radio"; input.name = "category"; input.value = key; input.checked = key === chosen;
  const name = el("span", "name", key ? categoryName(key) : t("all"));
  label.append(input, markLang(name, name.textContent));
  if (count !== null) label.append(el("span", "count", number(count)));
  return label;
}

/** "Show 10 more" / "Show fewer" under a filter list (hidden when everything fits). */
function moreButton(button, hiddenCount, open) {
  button.hidden = !open && hiddenCount <= 0;
  button.textContent = open ? t("fewerOptions") : t("moreOptions")(hiddenCount);
  button.setAttribute("aria-expanded", String(open));
}

// ===== Results: count, message, rows, more, empty =====
/** Everything below the pick card, from `last` and `cards`. */
function renderResults() {
  if (!last) return;
  const q = $("hq").value.trim();
  // "239 matches" on Results; "10 results for “Arduino Uno”" or "2,832 products" on Browse.
  $("result-count").textContent = view === "results" ? t("matches")(last.total, last.top)
    : q ? t("resultsFor")(last.total, q) : t("products")(last.total);
  // What the search had to relax (worded here, in the UI language).
  const p = last.message.params;
  const explain = { over_budget: () => t("over_budget")(p), outside_filters: () => t("outside_filters"),
    out_of_stock: () => t("out_of_stock"), closest: () => t("closest") }[last.kind];
  showMessage(explain ? explain() : "");
  renderDidYouMean();
  renderList();
  // "Showing 1–24 of 239" + Load more (Results); "Showing 24 of 2,832" + Show 24 more (Browse).
  const more = cards.length < last.total && last.page < last.pages;
  $("more").hidden = !cards.length;
  $("showing").textContent = view === "results" ? t("showing")(cards.length ? 1 : 0, cards.length, last.total)
    : t("showingOf")(cards.length, last.total);
  $("load-more").hidden = !more;
  $("load-more").textContent = view === "results" ? t("loadMore")
    : t("showMore")(Math.min(last.page_size, last.total - cards.length));
  renderEmpty();
}

/** "Did you mean …?": a button that searches for the corrected text. */
function renderDidYouMean() {
  const line = $("did-you-mean");
  line.replaceChildren();
  const fix = last && last.did_you_mean;
  line.hidden = !fix;
  if (!fix) return;
  const button = markLang(el("button", "link-btn", fix), fix);
  button.type = "button";
  button.addEventListener("click", () => freshSearch(fix));
  line.append(`${t("didYouMean")} `, button, "?");
}

/** The rows (Results, Browse list) or cards (Browse grid). Re-drawn whenever live prices
    or the pick arrive; the focused control is found again afterwards. */
function renderList() {
  const list = $("rows");
  list.classList.toggle("grid", view === "browse" && layout === "grid");
  let shown = cards;
  // "Only prices checked live" (Results): a filter on what is loaded, no new request.
  const liveOnly = view === "results" && $("live-only").checked;
  if (liveOnly) shown = cards.filter((c) => { const l = liveByUrl[mainOffer(c).url]; return l && l.status === "ok"; });
  const focus = rememberFocus(list);
  list.replaceChildren(...shown.map((c) => renderRow(c)));
  list.hidden = !shown.length;
  restoreFocus(focus);
  if (liveOnly && !shown.length && cards.length) showMessage(t("liveOnlyEmpty"));
}

/** Which row and which of its controls has the keyboard focus (to restore it). */
function rememberFocus(list) {
  const active = document.activeElement;
  if (!active || !list.contains(active)) return null;
  const row = active.closest(".row");
  return row ? { id: row.id, cls: active === row ? null : active.className } : null;
}

function restoreFocus(saved) {
  if (!saved) return;
  const row = document.getElementById(saved.id);
  if (!row) return;
  const target = saved.cls ? row.querySelector(`[class="${saved.cls}"]`) : row;
  (target || row).focus({ preventScroll: true });
}

/** The offer a card shows first: its cheapest (in stock) store, else the first. */
function mainOffer(card) {
  return card.offers.find((o) => o.url === card.cheapest) || card.offers[0];
}

/** One result row (or Browse card: the same markup, styled as a card by .rows.grid):
    photo, category, name (a link to the store page), store with its price marker, the
    price, and Open. A card sold by several stores can show them all ("+2 more stores"). */
function renderRow(card, isWeb = false) {
  const main = mainOffer(card);
  const live = isWeb ? null : liveByUrl[main.url];
  const stock = live && live.status === "ok" ? live.in_stock : main.in_stock;
  const row = el("li", "row" + (stock === false ? " out" : ""));
  row.id = card.id;
  row.tabIndex = -1;  // focusable, so "Compare" and "Load more" can move the focus here
  row.dataset.urls = card.offers.map((o) => o.url).join(" ");
  row.append(renderThumb(card.thumb, card.category));

  const body = el("div", "row-body");
  // Category line, with the agent's tag on its pick and alternative.
  const sub = subcategoryName(card.subcategory);
  const cat = el("p", "row-cat", sub ? `${categoryName(card.category)} › ${sub}` : categoryName(card.category));
  const tag = rowTag(card);
  if (tag) cat.append(el("span", "tag", ` · ${tag}`));
  const name = storeLink(markLang(el("a", "row-name", card.name), card.name), main.url);
  const metaLine = el("div", "row-meta");
  metaLine.append(el("span", "store", main.store), marker(main, live, isWeb));
  if (stock === false) metaLine.append(el("span", "out-label", t("outOfStock")));
  // Other stores: a toggle that lists every store's offer under the row.
  const others = card.offers.length - 1;
  if (others > 0) {
    const toggle = el("button", "link-btn", expanded.has(card.id) ? t("hideStores") : t("moreStores")(others));
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", String(expanded.has(card.id)));
    toggle.setAttribute("aria-controls", `${card.id}-offers`);
    toggle.addEventListener("click", () => {
      if (expanded.has(card.id)) expanded.delete(card.id); else expanded.add(card.id);
      renderList();
    });
    metaLine.append(toggle);
  }
  body.append(cat, name, metaLine);
  if (others > 0 && expanded.has(card.id)) body.append(renderOffers(card));
  row.append(body);

  // Price and Open: beside the row in a list, pinned to the bottom of a card.
  const foot = el("div", "card-foot");
  foot.append(priceNode(main, live, isWeb, "row-price"), openButton(main, card.name));
  row.append(foot);
  return row;
}

/** Each store's offer of a card: store (a link), marker, "cheapest", stock, price. */
function renderOffers(card) {
  const list = el("ul", "offers");
  list.id = `${card.id}-offers`;
  const manyStores = new Set(card.offers.map((o) => o.store)).size >= 2;  // one store's own offers aren't a comparison
  for (const offer of card.offers) {
    const live = liveByUrl[offer.url];
    const stock = live && live.status === "ok" ? live.in_stock : offer.in_stock;
    const item = el("li", "offer");
    item.append(storeLink(el("a", null, offer.store), offer.url), marker(offer, live, false));
    if (manyStores && offer.url === card.cheapest) item.append(el("span", "badge", t("cheapest")));
    if (stock === false) item.append(el("span", "out-label", t("outOfStock")));
    item.append(priceNode(offer, live, false));
    list.append(item);
  }
  return list;
}

/** The agent's tag for a row: on its pick, or on the alternative it offers. */
function rowTag(card) {
  const has = (url) => url && card.offers.some((o) => o.url === url);
  if (ai.pick && has(ai.pick.url)) return t("pickTag");
  const alt = ai.pick && ai.pick.alternative;
  if (alt && has(alt.url)) return t("altTag")[alt.kind];
  return null;
}

/** The price marker: live (a filled dot: the store page was read just now), or not
    verified (a hollow ring: the catalog price, a failed live check, or a web result). */
function marker(offer, live, isWeb) {
  if (isWeb || offer.source === "web") return el("span", "marker unverified", t("webPrice"));
  if (live && live.status === "ok") return el("span", "marker live", t("liveNow"));
  if (live) return el("span", "marker unverified", t("liveFailed"));
  const node = el("span", "marker unverified", t("catalogPrice"));
  // When the catalog read this price, as a tooltip ("Price checked yesterday") and for
  // screen readers, which don't read tooltips reliably.
  const when = priceChecked(offer);
  node.title = when;
  node.append(el("span", "visually-hidden", ` (${when})`));
  return node;
}

/** "Price checked yesterday" / "3 days ago" in the UI language. */
function priceChecked(offer) {
  const today = new Date(new Date().toISOString().slice(0, 10));  // midnight UTC today
  const days = Math.round((new Date(offer.checked) - today) / 86400000);  // ms per day
  return t("checked")(new Intl.RelativeTimeFormat(locale(), { numeric: "auto" }).format(days, "day"));
}

/** The price: the live one when the store page was read (with "was" when it changed),
    else the catalog's, muted (not verified). Also a struck-out pre-discount price. */
function priceNode(offer, live, isWeb, extra = "") {
  const ok = !isWeb && live && live.status === "ok";
  const node = el("span", `price ${extra}${ok ? "" : " muted"}`.trim(), money(ok ? live.price : offer.price));
  const was = ok && live.was !== null && live.was !== undefined ? live.was
    : offer.original_price && offer.price && offer.original_price > offer.price ? offer.original_price : null;
  if (was !== null) node.append(el("span", "was", ok ? t("liveWas")(money(was)) : money(was)));
  return node;
}

/** "Open": a 44px button-link to the store page (new tab); its full name says which. */
function openButton(offer, name) {
  const link = storeLink(el("a", "btn row-open", t("open")), offer.url);
  link.append(el("span", "visually-hidden", t("openName")(name, offer.store)));
  return link;
}

/** A product photo on a grey tile (lazy, sized so nothing jumps while it loads; 320 px
    on sharp screens), or the category's line icon when there is no photo. */
function renderThumb(thumb, category, className = "thumb") {
  const tile = el("div", className + (className === "thumb" ? "" : " thumb"));
  if (thumb) {
    const img = el("img");
    img.src = thumb.small;
    img.srcset = `${thumb.small} 1x, ${thumb.large} 2x`;
    img.width = 160; img.height = 160;  // the ratio reserves the space; CSS sets the size
    img.loading = "lazy"; img.decoding = "async";
    img.alt = "";  // decorative: the product's name is the link right beside it
    // A thumbnail that fails to load (deleted file): the icon instead of a broken image.
    img.addEventListener("error", () => tile.replaceChildren(categoryIcon(category)), { once: true });
    tile.append(img);
  } else {
    tile.append(categoryIcon(category));
  }
  return tile;
}

/** The category's line icon as an inline SVG (decorative: the name says what it is). */
function categoryIcon(category) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", CATEGORY_ICON[category] || CATEGORY_ICON.other);
  svg.append(path);
  return svg;
}

/** Nothing found: what to try next, plus categories to browse instead. */
function renderEmpty() {
  const box = $("empty");
  const show = last && last.kind === "none" && !cards.length && !(web && web.status === "ok");
  box.hidden = !show;
  if (!show) { box.replaceChildren(); return; }
  const q = $("hq").value.trim();
  const tips = el("ul");
  t("tips").forEach((tip) => tips.append(el("li", null, tip)));
  const chips = el("div", "chip-row");
  (meta ? meta.categories : []).slice(0, 8).forEach((c) => {
    const chip = el("a", "chip", categoryName(c.key));
    chip.href = `/browse?category=${encodeURIComponent(c.key)}`;
    chip.dataset.nav = "";
    chips.append(chip);
  });
  box.replaceChildren(markLang(el("h2", null, t("none")(q)), q), tips, el("p", "note", t("browseInstead")), chips);
}

// ===== Web results (Results only) =====
/** The "From the web (not verified)" section: running, its cards, or why it failed. */
function renderWeb() {
  const section = $("web-section");
  section.hidden = !web;
  if (!web) return;
  $("web-status").textContent = web.status === "running" ? t("webSearching")
    : web.status === "ok" ? "" : t("webUnavailable")(web.reason);
  const rows = web.status === "ok" ? web.cards.map((c) => renderRow(c, true)) : [];
  $("web-rows").replaceChildren(...rows);
  $("web-rows").hidden = !rows.length;
  if (last) renderEmpty();  // web results answer the request after all
}

function resetWeb() { web = null; renderWeb(); }

// ===== The agent (server-sent events) =====
/** Open an event stream (/api/stream, or /api/chat for a chat turn) and handle its
    events. hooks: done(data) / error() / request(data) for the chat. Events of a stream
    that was replaced are ignored. */
function openStream(url, hooks = {}) {
  const source = new EventSource(url);
  stream = source;
  const on = (name, handler) => source.addEventListener(name, (e) => {
    if (stream === source) handler(JSON.parse(e.data));
  });
  on("ai_start", () => startAi());
  on("agent_catalog", (data) => { flow.catalog = data; stepsChanged(); });
  on("live", (data) => {
    // Code's live check of the top results: each offer's price and stock now.
    flow.live = data;
    for (const r of data.results) liveByUrl[r.url] = r;
    stepsChanged();
    renderList();
  });
  on("fallback", () => { flow.fallback = true; stepsChanged(); });
  on("tool_start", (data) => { toolSteps.push({ ...data, done: null }); stepsChanged(); });
  on("tool_done", (data) => {
    const step = toolSteps.find((s) => s.n === data.n);
    if (step) { step.done = data; stepsChanged(); }
  });
  on("web_start", () => { web = { status: "running" }; renderWeb(); });
  on("web", (data) => { web = data; renderWeb(); });
  on("ai_done", (data) => {
    flow.picked = true;
    if (meta && data.ai_seconds) meta.ai_seconds = data.ai_seconds;
    finishAi(data);
    if (hooks.done) hooks.done(data);
  });
  on("ai_error", () => { failAi(); if (hooks.error) hooks.error(); });
  on("request", (data) => { if (hooks.request) hooks.request(data); });  // a chat turn's merged request
  on("done", () => { source.close(); if (stream === source) stream = null; });
  // A broken connection: stop (EventSource would reconnect and run the model again).
  source.onerror = () => {
    source.close();
    if (stream !== source) return;
    stream = null;
    if (ai.state === "running") { failAi(); if (hooks.error) hooks.error(); }
  };
}

/** Close the agent's stream (the server then stops the model). markChat: a chat answer
    that was still coming says it stopped; false when the next stream answers it instead
    (a new search, or a filter change, asks the agent again with the same chat hooks). */
function stopAgent(markChat = true) {
  if (stream) { stream.close(); stream = null; }
  const bubble = runningBubble();
  if (bubble && markChat) { Object.assign(bubble, { running: false, error: t("stopped") }); renderChat(); }
  clearInterval(aiTimer); aiTimer = null;
}

/** The agent started: the pick card shows "Working…" with a running timer. */
function startAi() {
  ai = { ...idleAi(), state: "running", started: Date.now() };
  flow = { started: true }; toolSteps = []; liveByUrl = {};
  pickOpen = false; whyOpen = false;
  clearInterval(aiTimer);
  aiTimer = setInterval(() => {
    const status = $("pick-status");
    if (status) status.textContent = workingText();
  }, 1000);
  renderPick();
  renderQuick();
}

/** "Working… 12 s · usually about 35 s" (the median of the last answers, from the server:
    web/timings.py). */
function workingText() {
  const usual = (meta && meta.ai_seconds) || 35;
  return t("working")(Math.round((Date.now() - ai.started) / 1000), usual);
}

/** The agent answered: the pick card, the rows' tags, the quick refinements. */
function finishAi(data) {
  clearInterval(aiTimer); aiTimer = null;
  ai = { ...ai, state: "done", text: data.text, pick: data.pick || null, link: data.link || null };
  announce(ai.pick ? `${t("pickLabel")}: ${ai.pick.name}, ${money(ai.pick.price)}, ${ai.pick.store}` : plain(ai.text));
  renderList();
  renderPick();
  renderQuick();
  stepsChanged();
}

function failAi() {
  clearInterval(aiTimer); aiTimer = null;
  ai = { ...ai, state: "error" };
  announce(t("aiUnavailable"));
  renderPick();
}

/** Say something once to screen readers (a polite live region; the pick card itself
    isn't one, or its timer would be read out every second). */
function announce(text) {
  $("announce").textContent = "";
  setTimeout(() => { $("announce").textContent = text; }, 50);  // a change, even for the same text
}

function resetAi() {
  clearInterval(aiTimer); aiTimer = null;
  ai = idleAi();
  flow = {}; toolSteps = []; liveByUrl = {};
  renderPick();
  renderQuick();
}

/** The agent's steps as data: [{text, state: ok | none | running}]. ok = found something
    (a check icon), none = found nothing (a dash), running = still going ("…"). */
function agentSteps() {
  const f = t("flow"), steps = [];
  if (!flow.started) return steps;
  if (flow.catalog) steps.push({ text: f.catalog(flow.catalog.total), state: flow.catalog.total ? "ok" : "none" });
  else steps.push({ text: f.catalogRunning, state: "running" });
  if (flow.live) {
    const read = flow.live.results.filter((r) => r.status === "ok").length;
    steps.push({ text: f.live(flow.live.results.length, flow.live.changed), state: read ? "ok" : "none" });
  } else if (flow.catalog && flow.catalog.total) {
    steps.push({ text: f.liveRunning(Math.min(5, flow.catalog.total)), state: "running" });
  }
  for (const step of toolSteps) {  // the model's tool calls (and code's guardrail search)
    const d = step.done;
    if (step.name === "search_web") {
      steps.push(!d ? { text: f.webRunning, state: "running" }
        : d.status === "ok" ? { text: f.web(d.detail.count), state: "ok" } : { text: f.webNone, state: "none" });
    } else if (step.name === "search_catalog" && d && d.status === "ok") {
      steps.push({ text: f.again(d.detail.shown), state: d.detail.shown ? "ok" : "none" });
    } else if (step.name === "check_price" && d && d.status !== "refused") {
      steps.push({ text: f.price(d.detail.store || hostOf(step.args.url)), state: d.status === "ok" ? "ok" : "none" });
    }
  }
  if (flow.picked) steps.push({ text: flow.fallback ? f.fallback : f.picked, state: "ok" });
  else if (flow.live && ai.state === "running") steps.push({ text: f.thinking, state: "running" });
  return steps;
}

/** The steps as an ordered list in 12px mono: "✓ Catalog · 14 found → ✓ 5 prices checked
    live · 0 changed → — Web · nothing usable → ✓ Picked". */
function renderSteps(steps) {
  const list = el("ol", "steps");
  steps.forEach((step, i) => {
    const item = el("li", step.state);
    if (i) { const arrow = el("span", "arrow", "→"); arrow.setAttribute("aria-hidden", "true"); item.append(arrow); }
    if (step.state !== "running") item.append(icon(step.state === "ok" ? "check" : "dash"));
    item.append(step.text);
    list.append(item);
  });
  return list;
}

/** A step started or ended: the pick card and the chat's waiting bubble show it. */
function stepsChanged() {
  renderPick();
  const bubble = runningBubble();
  if (bubble) { bubble.steps = agentSteps(); renderChat(); }
}

// ===== The agent's pick card (Results) =====
/** The pick card in its current state: working (timer and the steps so far), failed,
    nothing fits, or the pick (photo, store, name, reason, price, live badge, actions,
    the alternative, the steps). Phones fold the steps behind "N steps · how?". */
function renderPick() {
  const box = $("pick");
  if (view !== "results" || ai.state === "idle") { box.hidden = true; box.replaceChildren(); return; }
  box.hidden = false;
  box.classList.toggle("open", pickOpen);
  box.classList.toggle("why-open", whyOpen);
  const steps = agentSteps();

  // Top row: label, the model's name, and (phones) the steps toggle.
  const top = el("div", "pick-top");
  const label = el("h2", "pick-label", t("pickLabel"));
  label.id = "pick-label";
  top.append(label);
  if (meta && meta.model) top.append(el("span", "pick-model", t("model")(meta.model)));
  const toggle = el("button", "steps-toggle", t("stepsHow")(steps.length));
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", String(pickOpen));
  toggle.setAttribute("aria-controls", "pick-more");
  toggle.append(icon("chevron"));
  toggle.addEventListener("click", () => { pickOpen = !pickOpen; renderPick(); $("pick").querySelector(".steps-toggle").focus(); });
  top.append(toggle);
  const parts = [top];

  if (ai.state === "running") {
    const status = el("p", "pick-status", workingText());
    status.id = "pick-status";
    const bar = el("div", "progress");
    bar.setAttribute("aria-hidden", "true");
    parts.push(status, bar);
  } else if (ai.state === "error") {
    parts.push(el("p", "pick-text", t("aiUnavailable")));
  } else if (!ai.pick) {
    parts.push(markLang(el("p", "pick-text", plain(ai.text)), ai.text));  // nothing fits
  } else {
    parts.push(...pickBody(ai.pick));
  }
  // The steps row (and on phones, the why text) under the card.
  const more = el("div", "pick-more");
  more.id = "pick-more";
  more.append(renderSteps(steps));
  parts.push(more);
  box.replaceChildren(...parts);
}

/** The pick itself: body, actions, why, alternative. */
function pickBody(p) {
  const body = el("div", "pick-body");
  body.append(renderThumb(p.thumb, p.category, "pick-photo"));
  const info = el("div", "pick-info");
  info.append(el("p", "pick-store", p.store), markLang(el("h3", "pick-name", p.name), p.name),
    el("p", "pick-reason", reasonText(p)));
  const priceBox = el("div", "pick-price-box");
  priceBox.append(el("p", "pick-price", money(p.price)), pickMarker(p));
  body.append(info, priceBox);

  // Actions: open the store page; why (the agent's own sentence); compare (scrolls to the
  // alternative's row, when it is on the page).
  const actions = el("div", "pick-actions");
  const open = storeLink(el("a", "btn btn-light", t("openAt")(p.store)), p.url);
  open.append(icon("external"));
  const why = el("button", "btn btn-outline", t("why"));
  why.type = "button";
  why.setAttribute("aria-expanded", String(whyOpen));
  why.setAttribute("aria-controls", "pick-why");
  why.addEventListener("click", () => { whyOpen = !whyOpen; renderPick(); $("pick").querySelector(".btn-outline").focus(); });
  actions.append(open, why);
  const alt = p.alternative;
  const altRow = alt ? rowWithUrl(alt.url) : null;
  if (altRow) {
    const compare = el("button", "btn btn-outline", t("compare")[alt.kind]);
    compare.type = "button";
    compare.addEventListener("click", () => flashRow(rowWithUrl(alt.url)));
    actions.append(compare);
  }
  const whyText = markLang(el("p", "pick-why", plain(ai.text)), ai.text);
  whyText.id = "pick-why";
  const parts = [body, actions, whyText];

  // The alternative strip: "Best value: … 1,299.00 ₾" (a link to its store page).
  if (alt) {
    const strip = storeLink(el("a", "pick-alt"), alt.url);
    const what = el("span");
    what.append(el("span", "pick-alt-label", `${t("altLabel")[alt.kind]} `), markLang(el("span", "pick-alt-name", alt.name), alt.name));
    strip.append(what, el("span", "price", money(alt.price)));
    parts.push(strip);
  }
  return parts;
}

/** The pick's one-line reason, worded here from the server's facts (pick_json in
    web/app.py), in the UI language. */
function reasonText(p) {
  const r = t("reasons");
  let text;
  if (p.over !== null && p.over !== undefined) text = r.over(money(p.over));
  else if (p.reason === "budget_cheapest") text = r.budgetCheapest;
  else if (p.reason.startsWith("budget_")) {
    if (p.decided_by === "performance") text = r.budgetPerf;
    else if (p.decided_by && p.decided_by !== "price") {
      text = r.budgetSpec(lang === "ka" ? SPEC_KA[p.decided_by] || p.decided_by : p.decided_by, p.detail);
    } else text = r.budget;
  } else if (p.reason === "most_stores") text = r.most_stores(p.stores);
  else text = r[p.reason] || r.best_match;
  return p.web ? `${text} ${r.web}` : text;
}

/** The pick's badge: checked live just now, or the catalog / web price (hollow ring). */
function pickMarker(p) {
  if (p.web) return el("span", "marker unverified", t("webPrice"));
  if (p.checked) return el("span", `marker ${p.in_stock === false ? "unverified" : "live"}`, p.in_stock === false ? t("pickLiveOut") : t("pickLive"));
  return el("span", "marker unverified", t("pickCatalog"));
}

/** The row on the page that offers this URL, or null. */
function rowWithUrl(url) {
  return [...document.querySelectorAll("#rows .row")].find((r) => r.dataset.urls.split(" ").includes(url)) || null;
}

/** Bring a row into view, tint it for a moment, and move the focus there. */
function flashRow(row) {
  if (!row) return;
  row.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "center" });
  row.classList.add("flash");
  setTimeout(() => row.classList.remove("flash"), 1600);
  row.focus({ preventScroll: true });
}

// ===== Refine chat (Results) =====
/** A new conversation id (the server keeps each thread's memory: agent/graph.py MEMORY). */
function newThread() {
  return window.crypto && crypto.randomUUID ? crypto.randomUUID() : `t${Date.now()}${Math.random()}`;
}

/** A new conversation whose first turn is this search (the agent's answer fills it in). */
function beginConversation(q) {
  stopAgent();
  thread = newThread();
  chatLog = q ? [{ role: "user", text: q }, { role: "agent", running: true, steps: [] }] : [];
  renderChat();
}

/** The chat's agent message still waiting for its answer, or null. */
function runningBubble() {
  for (let i = chatLog.length - 1; i >= 0; i--) if (chatLog[i].role === "agent" && chatLog[i].running) return chatLog[i];
  return null;
}

/** What a stream tells the chat: the answer (or the failure) of its waiting message. */
function chatHooks() {
  return {
    done: (data) => finishBubble({ text: data.text, link: data.link }),
    error: () => finishBubble({ error: t("aiUnavailable") }),
  };
}

function finishBubble(result) {
  const bubble = runningBubble();
  if (!bubble) return;
  Object.assign(bubble, result, { running: false, steps: agentSteps() });
  renderChat();
}

/** The conversation: the user's messages on the right (accent), the agent's on the left
    (its steps in mono, then its answer and a link to the store page). */
function renderChat() {
  const log = $("chat-log");
  if (!chatLog.length) {
    log.replaceChildren(el("li", "empty-note", t("chatEmpty")));
  } else {
    log.replaceChildren(...chatLog.map((b) => {
      const item = el("li", `bubble ${b.role}`);
      if (b.role === "user") {
        item.append(b.text);
        return markLang(item, b.text);
      }
      if (b.steps && b.steps.length) item.append(renderSteps(b.steps));
      if (b.running) item.append(el("p", "bubble-text muted", t("agentWorking")));
      else if (b.error) item.append(el("p", "bubble-text failed", b.error));
      else {
        item.append(markLang(el("p", "bubble-text", plain(b.text)), b.text));
        if (b.link && /^https?:\/\//.test(b.link.url)) item.append(storeLink(el("a", null, t("openAt")(b.link.store)), b.link.url));
      }
      return item;
    }));
  }
  const body = log.closest(".chat-body");
  if (body) body.scrollTop = body.scrollHeight;
  // Phones: "Show conversation (3)" opens the messages as a sheet.
  $("chat-expand").textContent = t("conversation")(chatLog.length);
  $("chat-expand").hidden = !chatLog.length;
}

/** Quick refinements above the chat box, from the pick: "Cheaper?", "Under 1,300 ₾",
    "Only MSI" (agent/chat.py merges each into the last request). */
function renderQuick() {
  const box = $("quick-chips");
  const p = ai.state === "done" ? ai.pick : null;
  const q = t("quick"), texts = [];
  if (p && p.price) {
    texts.push(q.cheaper, q.under(roundDown(p.price * 0.8)));
    if (p.brand) texts.push(q.only(p.brand));
  }
  box.replaceChildren(...texts.map((text) => {
    const chip = markLang(el("button", "chip", text), text);
    chip.type = "button";
    chip.addEventListener("click", () => sendChat(text));
    return chip;
  }));
  box.hidden = !texts.length;
}

/** A round budget just below a price: 1,319 -> 1,300; 43.2 -> 43 (two significant digits). */
function roundDown(value) {
  const step = 10 ** Math.max(0, Math.floor(Math.log10(Math.max(value, 1))) - 1);
  return Math.max(1, Math.floor(value / step) * step);
}

/** Send a chat message: it refines the conversation's last request on the server
    (agent/chat.py); the page then shows the results for the merged request, and the
    agent's steps and answer arrive in the chat and on the pick card. */
function sendChat(text) {
  text = text.trim();
  if (!text || runningBubble()) return;  // one question at a time
  $("chat-input").value = "";
  if (!thread) thread = newThread();
  stopAgent();
  resetAi(); resetWeb();
  chatLog.push({ role: "user", text }, { role: "agent", running: true, steps: [] });
  renderChat();
  const params = currentParams();
  params.delete("q");
  params.set("thread", thread);
  params.set("message", text);
  openStream(`/api/chat?${params}`, {
    ...chatHooks(),
    // What is searched now: the rows show it (this stream brings the agent's answer).
    request: (data) => { $("hq").value = data.text; updateSortOptions(); runSearch({ keepStream: true }); },
  });
}

/** The chat column's tab: the conversation, or the search history. */
function selectTab(tab) {
  chatTab = tab;
  for (const name of ["refine", "history"]) {
    const button = $(`tab-${name}`);
    button.setAttribute("aria-selected", String(name === tab));
    button.tabIndex = name === tab ? 0 : -1;  // roving tabindex: arrow keys move between tabs
    $(`panel-${name}`).hidden = name !== tab;
  }
  if (tab === "history") loadHistory("history-list", "history-clear");
}

// ===== Search history =====
/** "5 minutes ago" in the UI language. */
function timeAgo(iso) {
  const seconds = (Date.now() - Date.parse(iso)) / 1000;
  const format = new Intl.RelativeTimeFormat(locale(), { numeric: "auto" });
  if (seconds < 60) return format.format(-Math.round(seconds), "second");
  if (seconds < 3600) return format.format(-Math.round(seconds / 60), "minute");
  if (seconds < 86400) return format.format(-Math.round(seconds / 3600), "hour");
  return format.format(-Math.round(seconds / 86400), "day");
}

/** Fill a history list (the chat tab or the drawer): each search or chat message with its
    time and the agent's answer; a click repeats it with its filters, × deletes it. */
async function loadHistory(listId, clearId) {
  const list = $(listId);
  let items;
  try {
    items = (await (await fetch("/api/history")).json()).items;
  } catch (e) {
    list.replaceChildren(el("li", "empty-note", t("serverDown")));
    return;
  }
  $(clearId).hidden = !items.length;
  if (!items.length) { list.replaceChildren(el("li", "empty-note", t("historyEmpty"))); return; }
  list.replaceChildren(...items.map((item) => {
    const row = el("li", "history-item");
    const open = el("button", "history-open");
    open.type = "button";
    const said = item.kind === "chat" && item.message ? item.message : item.query;
    open.append(markLang(el("span", "history-query", said), said));
    if (item.kind === "chat" && item.message && item.message !== item.query) open.append(el("span", "history-meta", t("searchedFor")(item.query)));
    open.append(el("span", "history-meta", timeAgo(item.created_at)));
    if (item.answer) open.append(markLang(el("span", "history-answer", plain(item.answer).slice(0, 160)), item.answer));
    open.addEventListener("click", () => { closeOverlays(false); navigate(`/?${new URLSearchParams(item.params)}`, { fresh: true }); });
    const remove = el("button", "icon-btn history-delete");
    remove.type = "button";
    remove.setAttribute("aria-label", t("deleteEntry"));
    remove.append(icon("x"));
    remove.addEventListener("click", async () => {
      await fetch(`/api/history/${item.id}`, { method: "DELETE" });
      loadHistory(listId, clearId);
    });
    row.append(open, remove);
    return row;
  }));
}

async function clearHistory(listId, clearId) {
  if (!window.confirm(t("clearConfirm"))) return;
  await fetch("/api/history", { method: "DELETE" });
  loadHistory(listId, clearId);
}

/** "History" in the header: on Results the chat column's tab (a sheet on phones);
    elsewhere a drawer. */
function openHistory() {
  if (view === "results") {
    selectTab("history");
    if (phone()) setChatOpen(true);
    else { $("chat").scrollIntoView({ block: "nearest" }); $("tab-history").focus(); }
    return;
  }
  lastFocus = document.activeElement;
  $("history-drawer").hidden = false;
  $("backdrop").hidden = false;
  loadHistory("drawer-list", "drawer-clear");
  $("drawer-close").focus();
}

// ===== Sheets (phones) and the drawer =====
/** The filter sheet (phones): the filters column over the whole screen. */
function setFiltersOpen(open) {
  if (open) lastFocus = document.activeElement;
  $("filters-col").classList.toggle("open", open);
  $("filters-open").setAttribute("aria-expanded", String(open));
  if (open) $("filters-close").focus();
  else if (lastFocus) lastFocus.focus();
}

/** The chat sheet (phones): the bottom bar grows into the whole conversation. */
function setChatOpen(open) {
  if (open) lastFocus = document.activeElement;
  $("chat").classList.toggle("open", open);
  $("chat-expand").setAttribute("aria-expanded", String(open));
  $("backdrop").hidden = !open;
  if (open) $("chat-close").focus();
  else if (lastFocus) lastFocus.focus();
}

/** Close whatever is open over the page; refocus=true returns the focus to what opened it. */
function closeOverlays(refocus = true) {
  const wasOpen = !$("history-drawer").hidden || $("chat").classList.contains("open") || $("filters-col").classList.contains("open");
  $("history-drawer").hidden = true;
  $("backdrop").hidden = true;
  $("chat").classList.remove("open");
  $("chat-expand").setAttribute("aria-expanded", "false");
  $("filters-col").classList.remove("open");
  $("filters-open").setAttribute("aria-expanded", "false");
  if (refocus && wasOpen && lastFocus) lastFocus.focus();
}

// ===== Home =====
/** The example chips: each runs its query (they all return real matches: eval chips). */
function renderHomeChips() {
  const box = $("home-chips");
  const label = $("try-label");
  const chips = (meta ? meta.examples : []).map((example) => {
    const chip = markLang(el("button", "chip", example), example);
    chip.type = "button";
    chip.addEventListener("click", () => freshSearch(example));
    return chip;
  });
  box.replaceChildren(label, ...chips);
}

// ===== "Know a store we're missing?" =====
async function suggestStore(event) {
  event.preventDefault();
  const domain = $("suggest-domain").value.trim();
  if (!domain) return;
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
  const status = $("suggest-status");
  status.textContent = message(result.domain || domain);
  status.classList.toggle("error", result.status === "invalid" || result.status === "error");
  if (result.status === "queued") $("suggest-domain").value = "";
}

// ===== Events =====
function bindEvents() {
  // Searches: Home's big box, the header's box (Results, Browse).
  $("home-search").addEventListener("submit", (e) => { e.preventDefault(); freshSearch($("home-q").value); });
  $("header-search").addEventListener("submit", (e) => { e.preventDefault(); freshSearch($("hq").value); });

  // Links inside the page (logo, Browse, Ask the agent, category chips): no reload. A
  // modified click (new tab, new window) is left to the browser.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[data-nav], #nav-ask, #ask-agent");
    if (!link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const url = new URL(link.href);
    const asking = link.id === "nav-ask" || link.id === "ask-agent";
    navigate(url.pathname + url.search, { fresh: asking && url.searchParams.has("q") });
  });

  // Filters: a change searches again (Results also asks the agent again); "Only prices
  // checked live" just filters the rows already loaded.
  $("filters").addEventListener("change", (e) => {
    if (e.target.id === "live-only") { showMessage(""); renderList(); return; }
    runSearch({ agent: view === "results" });
  });
  $("filters").addEventListener("submit", (e) => { e.preventDefault(); runSearch({ agent: view === "results" }); });
  $("reset-filters").addEventListener("click", () => {
    document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
    document.querySelectorAll('input[name="store"]').forEach((c) => { c.checked = false; });
    $("min-price").value = ""; $("max-price").value = "";
    $("in-stock").checked = true; $("live-only").checked = false;
    runSearch({ agent: view === "results" });
  });
  $("more-categories").addEventListener("click", () => { showAll.categories = !showAll.categories; renderFilters(); });
  $("more-stores").addEventListener("click", () => { showAll.stores = !showAll.stores; renderFilters(); });
  // The sort only reorders the rows: the agent's answer stays.
  $("sort").addEventListener("change", () => runSearch({ keepStream: true }));
  $("load-more").addEventListener("click", loadMore);

  // Browse: grid or list, remembered.
  document.querySelectorAll(".view-toggle button").forEach((b) => b.addEventListener("click", () => {
    layout = b.dataset.layout;
    try { localStorage.setItem("layout", layout); } catch (e) { /* private mode */ }
    document.querySelectorAll(".view-toggle button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    renderList();
  }));

  // Header: language, history; phone sheets.
  document.querySelectorAll(".lang-toggle button").forEach((b) => b.addEventListener("click", () => setLanguage(b.dataset.lang, true)));
  $("nav-history").addEventListener("click", openHistory);
  $("drawer-close").addEventListener("click", () => closeOverlays());
  $("drawer-clear").addEventListener("click", () => clearHistory("drawer-list", "drawer-clear"));
  $("backdrop").addEventListener("click", () => closeOverlays());
  $("filters-open").addEventListener("click", () => setFiltersOpen(true));
  $("filters-close").addEventListener("click", () => setFiltersOpen(false));
  $("filters-done").addEventListener("click", () => setFiltersOpen(false));
  $("chat-expand").addEventListener("click", () => setChatOpen(true));
  $("chat-close").addEventListener("click", () => setChatOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeOverlays(); });

  // Chat: Enter sends, Shift+Enter is a new line; tabs with arrow keys.
  $("chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendChat($("chat-input").value); });
  $("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendChat($("chat-input").value); }
  });
  $("chat-new").addEventListener("click", () => {
    stopAgent();
    thread = newThread(); chatLog = [];
    selectTab("refine"); renderChat();
    $("chat-input").focus();
  });
  $("tab-refine").addEventListener("click", () => selectTab("refine"));
  $("tab-history").addEventListener("click", () => selectTab("history"));
  document.querySelector(".tabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const next = chatTab === "refine" ? "history" : "refine";
    selectTab(next);
    $(`tab-${next}`).focus();
  });
  $("history-clear").addEventListener("click", () => clearHistory("history-list", "history-clear"));
  $("suggest-form").addEventListener("submit", suggestStore);

  // Back/forward: show the screen that address describes.
  window.addEventListener("popstate", () => show());
}

// ===== Start =====
async function init() {
  // Language: the remembered choice, else the browser's. Browse layout: remembered.
  let saved = null;
  try { saved = localStorage.getItem("lang"); layout = localStorage.getItem("layout") || layout; } catch (e) { /* private mode */ }
  document.querySelectorAll(".view-toggle button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.layout === layout)));
  const browserKa = (navigator.language || "").toLowerCase().startsWith("ka");
  bindEvents();
  try {
    meta = await (await fetch("/api/meta")).json();
  } catch (e) {
    meta = null;
  }
  lang = saved || (browserKa ? "ka" : "en");
  show();
  setLanguage(lang);
  if (!meta && view !== "home") showMessage(t("serverDown"), true);
}

document.addEventListener("DOMContentLoaded", init);
