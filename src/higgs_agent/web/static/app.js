/*
  Parts finder page logic (docs/redesign-spec.md). Plain JavaScript, no build step.

  Three screens in one page; the address decides which (show()):
    Home    /               big search and examples; nothing is loaded
    Chat    /?q=... /?c=... the agent as a conversation. ?q= starts one (its first
                            message); the address then becomes ?c=<thread>, a stored
                            conversation that reloads from GET /api/conversations/<thread>.
                            Each message is one GET /api/chat: server-sent events with the
                            merged request and its chips, the agent's steps, then its answer
                            (agent/graph.py on the server).
    Browse  /browse?q=...   GET /api/search only: plain search and filters, no LLM call
  Moving between screens uses history.pushState, so back/forward and reloads work.

  Safety: every text from the server (product names, store data, the agent's answer) goes
  into the page with textContent, never innerHTML, so it can't inject markup. Links from
  the server must be http(s) URLs, never "javascript:".

  Pipeline position: scrape -> catalog -> search -> agent -> [user interface]. Served by
  src/higgs_agent/web/app.py.
*/
"use strict";

// ===== Texts in both languages =====
const TEXT = {
  en: {
    title: "ARI", skip: "Skip to content", searchLabel: "What do you need?", search: "Search",
    searchShort: "Search the catalog", homePlaceholder: "e.g. Arduino starter kit under 80 GEL",
    eyebrow: "Georgian tech stores · one search", heroLine1: "Describe the part.", heroLine2: "Get one clear pick.",
    heroSub: "The agent searches the catalog, checks prices live on the store page, and goes to the web when the catalog falls short.",
    helper: "Type in English or ქართულად. “Under 1500” is read as a budget: you get the best quality within it, not just the cheapest.",
    try: "Try",
    step1Title: "Describe it your way", step1Text: "Name, budget, what it’s for. Broken spelling and mixed languages are fine.",
    step2Title: "The agent does the legwork", step2Text: "Catalog first, live price checks next, the web only when needed. Every step is shown.",
    step3Title: "One pick, with the why", step3Text: "Price, store and the reason it fits — then refine in chat: “cheaper?”, “only MSI”.",
    browseCatalog: "Browse catalog", askAgent: "Ask the agent", history: "History", navLabel: "Main", menu: "Menu", language: "Language",
    browseTitle: "Browse the catalog", browseSub: "Plain search and filters — instant, no agent in the loop.",
    notSure: "Not sure which fits?",
    filters: "Filters", reset: "Reset", close: "Close", category: "Category", all: "All", priceRange: "Price, ₾",
    minPrice: "Lowest price", maxPrice: "Highest price", from: "from", to: "to", store: "Store",
    inStockOnly: "In stock only", showResults: "Show results",
    sortBy: "Sort by", relevance: "Relevance", priceLowHigh: "Price: low to high",
    priceHighLow: "Price: high to low", newest: "Newest", mostStores: "Most stores",
    layout: "Layout", gridView: "Grid", listView: "List",
    clearHistory: "Clear history",
    footer: "Prices come from the stores’ pages. A green dot means the price was checked live just now; a hollow ring means it is the catalog price from the last scrape. Always confirm on the store’s site before buying.",
    suggestTitle: "Know a store we’re missing?",
    suggestHelp: "Tell us its website. We check that it allows automated access and lists prices in GEL before adding it.",
    suggestLabel: "Store website", suggest: "Suggest",
    resultsFor: (n, q) => `${number(n)} ${n === 1 ? "result" : "results"} for “${q}”`,
    products: (n) => (n === 1 ? "1 product" : `${number(n)} products`),
    showingOf: (b, n) => `Showing ${number(b)} of ${number(n)}`,
    showMore: (n) => `Show ${number(n)} more`,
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
    moreStores: (n) => `+${n} more ${n === 1 ? "store" : "stores"}`, hideStores: "Hide other stores",
    open: "Open", openName: (name, store) => ` ${name} at ${store} (opens in a new tab)`,
    catalogPrice: "catalog price", checked: (when) => `Price checked ${when}`,
    // ----- The chat -----
    conversations: "Conversations", openInBrowse: "Open in Browse", newChat: "New chat",
    chatLabel: "Message the agent", chatPlaceholder: "Ask a follow-up — “cheaper?”, “only MSI”, “for gaming”",
    chatPlaceholderShort: "Ask a follow-up…",
    send: "Send", disclaimer: "The agent can be wrong. Prices are checked live on store pages when possible.",
    today: "Today", yesterday: "Yesterday", earlier: "Earlier",
    model: (m) => `${m.replace(/:.*/, "")} · local`,
    modelCloud: (m) => `${m} · cloud`,  // hosted (Render): the LLM_PROVIDER model
    then: (x) => `, then ${x}`,
    kindOne: { "computers/laptop": "laptop", "computers/desktop": "PC", "computers/mini_pc": "mini PC" },
    kindMany: { "computers/laptop": "laptops", "computers/desktop": "PCs", "computers/mini_pc": "mini PCs" },
    summary: {
      searched: "Searched catalog", searchedKind: (k) => `Searched ${k}`, found: (n) => `${number(n)} found`,
      live: (n) => `${n} prices checked live`, web: (n) => `web · ${n} found`, webNone: "web · nothing usable",
      noExact: "no exact match", widened: "widened the search", fallback: "simple pick",
      steps: (n) => `${n} ${n === 1 ? "step" : "steps"}`,  // the phone's short line
    },
    working: (s, usual) => `Working… ${s} s · usually about ${usual} s on this computer`,
    workingCloud: (s, usual) => `Working… ${s} s · usually about ${usual} s`,
    searchingFor: "Searching for", theBudget: "the budget", and: " and ",
    carried: (list) => `${list} carried over from your last message. Remove one to drop it.`,
    removeChip: (x) => `Remove ${x}`, without: (x) => `Without ${x}`,
    labels: {
      best_match: "Best match", cheapest: "Cheapest fit", only_in_stock: "Only one in stock",
      most_stores: "Sold by the most stores", exact_part: "Exact part", budget: "Best within budget",
      budget_cheapest: "Cheapest", over: "Cheapest option · over budget", web: "From the web",
    },
    altLabel: {
      value: (saving, share) => `Best value · ${saving} cheaper${share ? `, ~${share}% of the speed` : ""}`,
      cheaper: (saving) => `Cheaper option · ${saving} less`,
    },
    livePrice: "live price", webPrice: "from the web · not verified", outNow: "out of stock now",
    seeAll: (n) => `See all ${number(n)} matches →`,
    clarify: {
      text: (one, many, terms, budget, from) => `No ${one} in the catalog has ${terms} for under ${budget}. ${cap(many)} with ${terms} start at ${from}. These are the two closest:`,
      keepTerms: (terms) => `Keeps the ${terms} · over budget`,
      keepBudget: (budget, weaker) => `Fits ${budget}${weaker ? " · weaker GPU" : ""}`,
      question: (terms, budget) => `Which matters more to you: the ${terms} or the ${budget} budget?`,
      raise_budget: (terms) => `Keep ${terms}, raise the budget`,
      keep_budget: (budget) => `Keep ${budget}, any GPU`,
      chip_ok: (chip) => `${chip} is fine`,
    },
    aiUnavailable: "The agent is unavailable. Start Ollama (ollama serve) and check that qwen3:8b is pulled.",
    aiUnavailableCloud: "The agent is unavailable right now (its AI service didn’t answer). Try again in a minute; the catalog search above still works.",
    // The site's guards (web/guard.py): a turn over the rate limit, an input over 200 characters.
    busy: "The agent is busy with other questions. Try again in a moment.",
    tooLong: "That’s a bit long. Please keep it under 200 characters.",
    stopped: "Stopped: another conversation started.",
    noAnswer: "No answer: the page was closed before the agent finished.",
    loading: "Loading the conversation…", notFound: "This conversation isn’t in the history any more.",
    // The agent's steps (the unfolded list under each answer).
    flow: {
      catalogRunning: "Searching the catalog…",
      catalog: (n) => `Catalog · ${number(n)} found`,
      liveRunning: (n) => `Checking ${n} prices live…`,
      live: (n, c) => `${n} prices checked live · ${c} changed`,
      webRunning: "Searching the web…",
      web: (n) => `Web · ${n} found`,
      webNone: "Web · nothing usable",
      againRunning: "Searching the catalog again…",
      again: (n) => `Catalog again · ${n} found`,
      priceRunning: (store) => `Checking the price on ${store}…`,
      price: (store) => `Store price · ${store}`,
      thinking: "Thinking…",
      picked: "Picked",
      fallback: "Picked (simple pick: the AI took too long)",
      fallbackError: "Picked (simple pick: the AI service didn’t answer)",
    },
    historyEmpty: "No conversations yet.", clearConfirm: "Delete every conversation?",
    deleteEntry: "Delete this conversation",
    suggestStatus: {
      checking: (d) => `Thanks! Checking ${d} now: is it a tech store that allows automated access and lists prices in GEL? This takes a few minutes.`,
      added: (d, r) => `${d} was added! ${r.products ? `${number(r.products)} products are already searchable; the rest` : "Its products"} arrive over the next hours.`,
      failed: (d, r) => `${d} wasn’t added: ${r.reason || "it didn’t pass the checks"}.`,
      known: (d) => `${d} is already in our store list.`,
      invalid: () => "That doesn’t look like a website address. Example: newshop.ge",
      limit: () => "We’ve had a lot of suggestions today. Please try again tomorrow.",
      error: () => "Couldn’t send it. Is the server still running?",
    },
  },
  ka: {
    title: "ARI", skip: "შიგთავსზე გადასვლა", searchLabel: "რას ეძებთ?", search: "ძიება",
    searchShort: "კატალოგში ძიება", homePlaceholder: "მაგ.: Arduino-ს ნაკრები 80 ლარამდე",
    eyebrow: "ქართული ტექნიკის მაღაზიები · ერთი ძიება", heroLine1: "აღწერეთ ნაწილი.", heroLine2: "მიიღეთ ერთი მკაფიო არჩევანი.",
    heroSub: "აგენტი ეძებს კატალოგში, ფასებს პირდაპირ მაღაზიის გვერდზე ამოწმებს და ინტერნეტს მაშინ მიმართავს, როცა კატალოგი არ კმარა.",
    helper: "წერეთ ქართულად ან ინგლისურად. „1500-მდე“ ბიუჯეტად იკითხება: მიიღებთ საუკეთესო ხარისხს ამ ფარგლებში და არა უბრალოდ ყველაზე იაფს.",
    try: "სცადეთ",
    step1Title: "აღწერეთ თქვენებურად", step1Text: "სახელი, ბიუჯეტი, დანიშნულება. შეცდომები და შერეული ენები პრობლემა არ არის.",
    step2Title: "აგენტი თავად ეძებს", step2Text: "ჯერ კატალოგი, მერე ფასების პირდაპირ შემოწმება, ინტერნეტი მხოლოდ საჭიროებისას. ყველა ნაბიჯი ჩანს.",
    step3Title: "ერთი არჩევანი, მიზეზით", step3Text: "ფასი, მაღაზია და რატომ შეესაბამება — შემდეგ დააზუსტეთ ჩატში: „უფრო იაფი?“, „მხოლოდ MSI“.",
    browseCatalog: "კატალოგი", askAgent: "ჰკითხეთ აგენტს", history: "ისტორია", navLabel: "მთავარი მენიუ", menu: "მენიუ", language: "ენა",
    browseTitle: "კატალოგის დათვალიერება", browseSub: "უბრალო ძიება და ფილტრები — მყისიერად, აგენტის გარეშე.",
    notSure: "არ იცით, რომელი შეესაბამება?",
    filters: "ფილტრები", reset: "გასუფთავება", close: "დახურვა", category: "კატეგორია", all: "ყველა", priceRange: "ფასი, ₾",
    minPrice: "მინიმალური ფასი", maxPrice: "მაქსიმალური ფასი", from: "დან", to: "მდე", store: "მაღაზია",
    inStockOnly: "მხოლოდ მარაგში", showResults: "შედეგების ჩვენება",
    sortBy: "დალაგება", relevance: "შესაბამისობით", priceLowHigh: "ფასი: ზრდადობით",
    priceHighLow: "ფასი: კლებადობით", newest: "უახლესი", mostStores: "მაღაზიების რაოდენობით",
    layout: "განლაგება", gridView: "ბადე", listView: "სია",
    clearHistory: "ისტორიის გასუფთავება",
    footer: "ფასები მაღაზიების გვერდებიდანაა. მწვანე წერტილი ნიშნავს, რომ ფასი ახლახან პირდაპირ შემოწმდა; ცარიელი რგოლი — კატალოგის ფასია ბოლო განახლებიდან. ყიდვამდე გადაამოწმეთ მაღაზიის საიტზე.",
    suggestTitle: "იცით მაღაზია, რომელიც აქ არ არის?",
    suggestHelp: "მოგვწერეთ მისი ვებგვერდი. დამატებამდე ვამოწმებთ, რომ ავტომატურ წვდომას იძლევა და ფასები ლარშია.",
    suggestLabel: "მაღაზიის ვებგვერდი", suggest: "გაგზავნა",
    resultsFor: (n, q) => `${number(n)} შედეგი: „${q}“`,
    products: (n) => `${number(n)} პროდუქტი`,
    showingOf: (b, n) => `ნაჩვენებია ${number(b)}, სულ ${number(n)}`,
    showMore: (n) => `კიდევ ${number(n)}-ის ჩვენება`,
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
    moreStores: (n) => `+${n} მაღაზია`, hideStores: "სხვა მაღაზიების დამალვა",
    open: "გახსნა", openName: (name, store) => ` ${name}, ${store} (ახალ ჩანართში)`,
    catalogPrice: "კატალოგის ფასი", checked: (when) => `ფასი შემოწმდა: ${when}`,
    conversations: "საუბრები", openInBrowse: "კატალოგში გახსნა", newChat: "ახალი ჩატი",
    chatLabel: "შეტყობინება აგენტს", chatPlaceholder: "დააზუსტეთ — „უფრო იაფი?“, „მხოლოდ MSI“, „თამაშებისთვის“",
    chatPlaceholderShort: "დააზუსტეთ…",
    send: "გაგზავნა", disclaimer: "აგენტი შეიძლება შეცდეს. ფასები, სადაც შესაძლებელია, პირდაპირ მაღაზიის გვერდზე მოწმდება.",
    today: "დღეს", yesterday: "გუშინ", earlier: "უფრო ადრე",
    model: (m) => `${m.replace(/:.*/, "")} · ლოკალური`,
    modelCloud: (m) => `${m} · ღრუბელში`,
    then: (x) => `, შემდეგ ${x}`,
    kindOne: { "computers/laptop": "ლეპტოპი", "computers/desktop": "კომპიუტერი", "computers/mini_pc": "მინი კომპიუტერი" },
    kindMany: { "computers/laptop": "ლეპტოპები", "computers/desktop": "კომპიუტერები", "computers/mini_pc": "მინი კომპიუტერები" },
    summary: {
      searched: "კატალოგში ძიება", searchedKind: (k) => `ძიება: ${k}`, found: (n) => `ნაპოვნია ${number(n)}`,
      live: (n) => `${n} ფასი შემოწმდა პირდაპირ`, web: (n) => `ინტერნეტი · ნაპოვნია ${n}`,
      webNone: "ინტერნეტი · გამოსადეგი ვერაფერი", noExact: "ზუსტი დამთხვევა არ არის", widened: "ძიება გაფართოვდა",
      fallback: "მარტივი არჩევანი",
      steps: (n) => `${n} ნაბიჯი`,  // the phone's short line
    },
    working: (s, usual) => `მუშაობს… ${s} წმ · ამ კომპიუტერზე ჩვეულებრივ დაახლოებით ${usual} წმ`,
    workingCloud: (s, usual) => `მუშაობს… ${s} წმ · ჩვეულებრივ დაახლოებით ${usual} წმ`,
    searchingFor: "ვეძებ", theBudget: "ბიუჯეტი", and: " და ",
    carried: (list) => `${list} წინა შეტყობინებიდან გადმოვიდა. წაშალეთ, თუ აღარ გჭირდებათ.`,
    removeChip: (x) => `${x}-ის წაშლა`, without: (x) => `${x}-ის გარეშე`,
    labels: {
      best_match: "საუკეთესო დამთხვევა", cheapest: "ყველაზე იაფი შესაფერისი", only_in_stock: "ერთადერთი მარაგში",
      most_stores: "ყველაზე მეტ მაღაზიაში", exact_part: "ზუსტი ნაწილი", budget: "საუკეთესო ბიუჯეტში",
      budget_cheapest: "ყველაზე იაფი", over: "ყველაზე იაფი · ბიუჯეტს აჭარბებს", web: "ინტერნეტიდან",
    },
    altLabel: {
      value: (saving, share) => `საუკეთესო ფასი/ხარისხი · ${saving}-ით იაფი${share ? `, სიჩქარის ~${share}%` : ""}`,
      cheaper: (saving) => `უფრო იაფი · ${saving}-ით ნაკლები`,
    },
    livePrice: "პირდაპირი ფასი", webPrice: "ინტერნეტიდან · გადაუმოწმებელი", outNow: "ახლა მარაგში არ არის",
    seeAll: (n) => `ყველა ${number(n)} შედეგის ნახვა →`,
    clarify: {
      text: (one, many, terms, budget, from) => `კატალოგში ${budget}-მდე ${terms}-ით ${one} ვერ მოიძებნა. ${terms}-ით ${many} ${from}-დან იწყება. ორი ყველაზე ახლო ვარიანტი:`,
      keepTerms: (terms) => `ინარჩუნებს ${terms}-ს · ბიუჯეტს აჭარბებს`,
      keepBudget: (budget, weaker) => `ჯდება ${budget}-ში${weaker ? " · სუსტი ვიდეობარათი" : ""}`,
      question: (terms, budget) => `რა უფრო მნიშვნელოვანია: ${terms} თუ ${budget} ბიუჯეტი?`,
      raise_budget: (terms) => `დავტოვოთ ${terms}, გავზარდოთ ბიუჯეტი`,
      keep_budget: (budget) => `დავტოვოთ ${budget}, ნებისმიერი ვიდეობარათი`,
      chip_ok: (chip) => `${chip}-იც კარგია`,
    },
    aiUnavailable: "აგენტი მიუწვდომელია. ჩართეთ Ollama (ollama serve) და შეამოწმეთ, რომ qwen3:8b ჩამოტვირთულია.",
    aiUnavailableCloud: "აგენტი ახლა მიუწვდომელია (AI სერვისმა არ უპასუხა). სცადეთ ერთ წუთში; კატალოგში ძიება მუშაობს.",
    busy: "აგენტი სხვა კითხვებითაა დაკავებული. სცადეთ ცოტა ხანში.",
    tooLong: "ცოტა გრძელია. გთხოვთ, 200 სიმბოლოზე ნაკლები დაწერეთ.",
    stopped: "შეწყდა: დაიწყო სხვა საუბარი.",
    noAnswer: "პასუხი არ არის: გვერდი დაიხურა, სანამ აგენტი დაასრულებდა.",
    loading: "საუბარი იტვირთება…", notFound: "ეს საუბარი ისტორიაში აღარ არის.",
    flow: {
      catalogRunning: "კატალოგში ძიება…",
      catalog: (n) => `კატალოგი · ნაპოვნია ${number(n)}`,
      liveRunning: (n) => `${n} ფასის პირდაპირ შემოწმება…`,
      live: (n, c) => `${n} ფასი შემოწმდა · შეიცვალა ${c}`,
      webRunning: "ინტერნეტით ძიება…",
      web: (n) => `ინტერნეტი · ნაპოვნია ${n}`,
      webNone: "ინტერნეტი · გამოსადეგი ვერაფერი",
      againRunning: "კატალოგში ხელახალი ძიება…",
      again: (n) => `კატალოგი ხელახლა · ნაპოვნია ${n}`,
      priceRunning: (store) => `ფასის შემოწმება: ${store}…`,
      price: (store) => `ფასი მაღაზიაში · ${store}`,
      thinking: "ფიქრობს…",
      picked: "არჩეულია",
      fallback: "არჩეულია (მარტივი არჩევანი: AI-მ ძალიან დიდხანს იფიქრა)",
      fallbackError: "არჩეულია (მარტივი არჩევანი: AI სერვისმა არ უპასუხა)",
    },
    historyEmpty: "საუბრები ჯერ არ არის.", clearConfirm: "წავშალოთ ყველა საუბარი?",
    deleteEntry: "ამ საუბრის წაშლა",
    suggestStatus: {
      checking: (d) => `გმადლობთ! ${d}-ს ახლა ვამოწმებთ: ტექნიკის მაღაზიაა, ავტომატურ წვდომას იძლევა და ფასები ლარშია? ამას რამდენიმე წუთი სჭირდება.`,
      added: (d, r) => `${d} დაემატა! ${r.products ? `${number(r.products)} პროდუქტი უკვე იძებნება; დანარჩენი` : "მისი პროდუქტები"} მომდევნო საათებში დაემატება.`,
      failed: (d, r) => `${d} არ დაემატა: ${r.reason || "შემოწმება ვერ გაიარა"}.`,
      known: (d) => `${d} უკვე ჩვენს სიაშია.`,
      invalid: () => "ეს ვებგვერდის მისამართს არ ჰგავს. მაგალითად: newshop.ge",
      limit: () => "დღეს ბევრი შემოთავაზება მივიღეთ. გთხოვთ, ხვალ სცადოთ.",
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

const PAGE_TOP = 5;  // stores listed before "Show N more"

// ===== State =====
let lang = "en";            // UI language: "en" or "ka"
let meta = null;            // /api/meta: categories, stores, examples, model, ai_seconds
let view = "home";          // the screen shown: home / chat / browse
// Browse
let last = null;            // the last /api/search answer (its first page)
let cards = [];             // every card loaded so far ("Show more" appends)
let page = 1;               // the last page loaded
let searchSeq = 0;          // numbers each search, so a late answer to an old one is ignored
let expanded = new Set();   // card ids whose other stores are shown
let layout = "grid";        // "grid" or "list" (remembered)
let showAll = { categories: true, stores: false };  // "Show N more" opened
// Chat
let conv = { thread: null, turns: [], loaded: false, missing: false };  // the open conversation
let convList = [];          // /api/conversations: the sidebar's list
let chatStream = null;      // the EventSource of the turn being answered
let turnTimer = null;       // interval updating "Working… 12 s"
let lastFocus = null;       // the element to focus again when a sheet or drawer closes

const $ = (id) => document.getElementById(id);
const t = (key) => TEXT[lang][key];
const locale = () => (lang === "ka" ? "ka-GE" : "en-GB");
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
// The agent's model runs in the cloud (Render: /api/meta says local: false), not in the
// laptop's Ollama: the page then doesn't say "local", "on this computer" or "start Ollama".
const hosted = () => !!meta && meta.local === false;
const phone = window.matchMedia("(max-width: 639.98px)");  // the CSS's phone breakpoint

// ===== Small helpers =====
/** A count as "2,832" (or the Georgian number format). */
function number(value) { return new Intl.NumberFormat(locale()).format(value); }

/** A price as "1,599.00 ₾": always two decimals (mono in the page); "?" when unknown. */
function money(value) {
  if (value === null || value === undefined) return "?";
  const format = new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${format.format(value)} ₾`;
}

/** A budget as "2,000 ₾" (whole lari, as people say it). */
function budgetText(value) { return `${number(Math.round(value))} ₾`; }

/** "laptops" -> "Laptops". */
function cap(text) { return text ? text[0].toUpperCase() + text.slice(1) : text; }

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

/** The answer without "[n]" citations (the cards show the products themselves). */
function plain(text) { return String(text || "").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/\[\d+\]\s*/g, ""); }

/** A new conversation id (the server keeps each thread's memory: agent/graph.py MEMORY,
    and its turns: web/history.py). */
function newThread() {
  return window.crypto && crypto.randomUUID ? crypto.randomUUID() : `t${Date.now()}${Math.random()}`;
}

/** The composer's hint: the examples on wide screens, "Ask a follow-up…" on phones
    (the long one wraps there). */
function composerPlaceholder() {
  $("chat-input").placeholder = phone.matches ? t("chatPlaceholderShort") : t("chatPlaceholder");
}

/** Say something once to screen readers (a polite live region). */
function announce(text) {
  $("announce").textContent = "";
  setTimeout(() => { $("announce").textContent = text; }, 50);  // a change, even for the same text
}

// ===== Screens and the address bar =====
/** Which screen the address asks for: /browse; / with a query or a conversation (the
    chat); else Home. */
function viewFromUrl() {
  const path = location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/browse") return "browse";
  const params = new URLSearchParams(location.search);
  return params.get("q") || params.get("c") ? "chat" : "home";
}

/** Go to another address inside the page (no reload) and show its screen. */
function navigate(url) {
  history.pushState(null, "", url);
  show();
}

/** Show the screen the address describes (first load, navigate, back/forward). */
function show() {
  // An old link "/?category=x" (the landing page used to browse): now that is Browse.
  let params = new URLSearchParams(location.search);
  if (viewFromUrl() === "home" && [...params.keys()].length) {
    history.replaceState(null, "", `/browse?${params}`);
    params = new URLSearchParams(location.search);
  }
  view = viewFromUrl();
  document.body.dataset.view = view;
  closeOverlays(false);
  if (view === "chat") {
    openConversation(params);
    return;
  }
  document.title = view === "browse" ? `${t("browseTitle")} · ${t("title")}` : t("title");
  if (view === "home") {
    $("home-q").value = "";
    return;
  }
  formFromUrl(params);
  updateLinks();
  runSearch();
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
  if (view === "home") document.title = t("title");
  composerPlaceholder();
  updateSortOptions();
  renderHomeChips();
  if (meta) { renderFilters(); $("model-name").textContent = t(hosted() ? "modelCloud" : "model")(meta.model); }
  if (last) renderResults();
  renderChatAll();
  if (!$("history-drawer").hidden) renderDrawer();
}

// ===================================================================== //
// ===== Browse: plain search and filters (no agent) =====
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

/** Fill the search form from the address (first load, back/forward). Category and stores
    are read from the address by renderFilters. */
function formFromUrl(params) {
  $("hq").value = params.get("q") || "";
  $("min-price").value = params.get("min_price") || "";
  $("max-price").value = params.get("max_price") || "";
  $("in-stock").checked = params.get("in_stock") !== "false";
  const sorts = ["relevance", "price", "price_desc", "newest", "stores"];
  $("sort").value = sorts.includes(params.get("sort")) ? params.get("sort") : defaultSort(params.get("q"));
  updateSortOptions();
  if (meta) renderFilters(params);
}

/** Without a query there is nothing to be relevant to: hide "Relevance". Hidden +
    disabled, because some browsers ignore hidden on <option>. */
function updateSortOptions() {
  const relevance = $("sort").querySelector('option[value="relevance"]');
  const noQuery = !$("hq").value.trim();
  relevance.hidden = relevance.disabled = noQuery;
  if (noQuery && $("sort").value === "relevance") $("sort").value = "stores";
}

/** "Ask the agent" asks about the same words (a real href, so a middle click opens it in
    a new tab; a plain click starts the conversation here). */
function updateLinks() {
  const q = new URLSearchParams(location.search).get("q");
  const ask = q ? `/?${new URLSearchParams({ q })}` : "/";
  $("nav-ask").href = ask;
  $("ask-agent").href = ask;
}

/** Run the current search: page 1 of the catalog results. Side effects: a request; the
    address bar shows the search (replaceState: no new history entry). */
async function runSearch() {
  const seq = ++searchSeq;
  const params = currentParams();
  history.replaceState(null, "", params.toString() ? `/browse?${params}` : "/browse");
  updateLinks();
  cards = []; page = 1; expanded = new Set();
  $("result-count").textContent = t("searching");
  $("results").setAttribute("aria-busy", "true");
  let data;
  try {
    data = await fetchPage(params, 1);
  } catch (e) {
    if (seq !== searchSeq) return;
    last = null;
    $("rows").replaceChildren(); $("more").hidden = true; $("empty").hidden = true;
    $("result-count").textContent = "";
    showMessage(t(e.code === "too_long" ? "tooLong" : "serverDown"), true);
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
}

/** GET one page of /api/search. */
async function fetchPage(params, n) {
  const query = new URLSearchParams(params);
  if (n > 1) query.set("page", String(n));
  const response = await fetch(`/api/search?${query}`);
  if (response.status === 400) {  // the server refuses words over 200 characters
    const error = new Error("too long");
    error.code = ((await response.json()) || {}).error;
    throw error;
  }
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

/** "Show more": the next page, added under the cards already shown. Keyboard users land
    on the first new card. */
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

/** A new search typed in a search box, an example chip, or "Did you mean": Home asks the
    agent (a new conversation); Browse stays on Browse with the category back at "All" (a
    category chosen earlier hid every HDMI cable from a later "HDMI კაბელი" search); price,
    stores and sort stay. */
function freshSearch(q) {
  q = q.trim();
  if (!q) return;
  if (view !== "browse") {
    navigate(`/?${new URLSearchParams({ q })}`);
    return;
  }
  $("hq").value = q;
  document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
  const params = currentParams();
  params.delete("category");
  if (params.get("sort") === "stores") params.delete("sort");  // a new query starts from the ranking
  navigate(`/browse?${params}`);
}

/** One line under the count; error=true makes it red. */
function showMessage(text, error = false) {
  $("message").textContent = text || "";
  $("message").classList.toggle("error", error);
  $("message").hidden = !text;
}

/** Category radios and store checkboxes with counts. Categories count this query's cards
    when the search says so (category_counts), else the catalog's (/api/meta): every
    category is listed. Stores: the 5 largest, then "Show N more". */
function renderFilters(params = new URLSearchParams(location.search)) {
  if (!meta) return;
  const chosen = params.get("category") || "";
  const counts = last && last.category_counts ? last.category_counts : meta.categories;
  const options = counts.map((c) => ({ key: c.key, count: c.count }));
  if (chosen && !options.some((c) => c.key === chosen)) options.push({ key: chosen, count: 0 });
  $("category-options").replaceChildren(categoryOption("", null, chosen), ...options.map((c) => categoryOption(c.key, c.count, chosen)));
  $("more-categories").hidden = true;

  const chosenStores = params.getAll("store");
  // Alphabetical, so a store is easy to find (the counts stay beside the names).
  const stores = [...meta.stores].sort((a, b) => a.domain.localeCompare(b.domain));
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

/** The count, the note, the cards, "Show more", the empty state, from `last` and `cards`. */
function renderResults() {
  if (!last) return;
  const q = $("hq").value.trim();
  // "10 results for “Arduino Uno”", or "2,832 products" without words.
  $("result-count").textContent = q ? t("resultsFor")(last.total, q) : t("products")(last.total);
  // What the search had to relax (worded here, in the UI language).
  const p = last.message.params;
  const explain = { over_budget: () => t("over_budget")(p), outside_filters: () => t("outside_filters"),
    out_of_stock: () => t("out_of_stock"), closest: () => t("closest") }[last.kind];
  showMessage(explain ? explain() : "");
  renderDidYouMean();
  renderList();
  // "Showing 24 of 2,832" + "Show 24 more".
  const more = cards.length < last.total && last.page < last.pages;
  $("more").hidden = !cards.length;
  $("showing").textContent = t("showingOf")(cards.length, last.total);
  $("load-more").hidden = !more;
  $("load-more").textContent = t("showMore")(Math.min(last.page_size, last.total - cards.length));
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

/** The cards (grid) or rows (list); the focused control is found again afterwards. */
function renderList() {
  const list = $("rows");
  list.classList.toggle("grid", layout === "grid");
  const active = document.activeElement;
  const focus = active && list.contains(active) ? { id: active.closest(".row").id, cls: active.className } : null;
  list.replaceChildren(...cards.map(renderRow));
  list.hidden = !cards.length;
  if (focus && $(focus.id)) {
    const target = $(focus.id).querySelector(`[class="${focus.cls}"]`) || $(focus.id);
    target.focus({ preventScroll: true });
  }
}

/** The offer a card shows first: its cheapest (in stock) store, else the first. */
function mainOffer(card) {
  return card.offers.find((o) => o.url === card.cheapest) || card.offers[0];
}

/** One product (a card in the grid, a row in the list: the same markup): photo,
    category, name (a link to the store page), store with its price marker, the price,
    and Open. A product several stores sell can list them all ("+2 more stores"). */
function renderRow(card) {
  const main = mainOffer(card);
  const row = el("li", "row" + (main.in_stock === false ? " out" : ""));
  row.id = card.id;
  row.tabIndex = -1;  // focusable, so "Show more" can move the focus here
  row.append(renderThumb(card.thumb, card.category));

  const body = el("div", "row-body");
  const sub = subcategoryName(card.subcategory);
  const cat = el("p", "row-cat", sub ? `${categoryName(card.category)} › ${sub}` : categoryName(card.category));
  const name = storeLink(markLang(el("a", "row-name", card.name), card.name), main.url);
  const metaLine = el("div", "row-meta");
  metaLine.append(el("span", "store", main.store), catalogMarker(main));
  if (main.in_stock === false) metaLine.append(el("span", "out-label", t("outOfStock")));
  // Other stores: a toggle that lists every store's offer under the product.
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

  // Price and Open: pinned to the bottom of a card, beside a row.
  const foot = el("div", "card-foot");
  foot.append(priceNode(main, "row-price"), openButton(main.url, main.store, card.name));
  row.append(foot);
  return row;
}

/** Each store's offer of a product: store (a link), marker, "cheapest", stock, price. */
function renderOffers(card) {
  const list = el("ul", "offers");
  list.id = `${card.id}-offers`;
  const manyStores = new Set(card.offers.map((o) => o.store)).size >= 2;  // one store's own offers aren't a comparison
  for (const offer of card.offers) {
    const item = el("li", "offer");
    item.append(storeLink(el("a", null, offer.store), offer.url), catalogMarker(offer));
    if (manyStores && offer.url === card.cheapest) item.append(el("span", "badge", t("cheapest")));
    if (offer.in_stock === false) item.append(el("span", "out-label", t("outOfStock")));
    item.append(priceNode(offer));
    list.append(item);
  }
  return list;
}

/** Browse's marker: always the catalog price (a hollow ring: Browse reads no store page),
    with the date it was read as a tooltip ("Price checked yesterday") and for screen
    readers, which don't read tooltips reliably. */
function catalogMarker(offer) {
  const node = el("span", "marker unverified", t("catalogPrice"));
  const today = new Date(new Date().toISOString().slice(0, 10));  // midnight UTC today
  const days = Math.round((new Date(offer.checked) - today) / 86400000);  // ms per day
  const when = t("checked")(new Intl.RelativeTimeFormat(locale(), { numeric: "auto" }).format(days, "day"));
  node.title = when;
  node.append(el("span", "visually-hidden", ` (${when})`));
  return node;
}

/** The catalog price, muted (not verified live), with a struck-out pre-discount price. */
function priceNode(offer, extra = "") {
  const node = el("span", `price muted ${extra}`.trim(), money(offer.price));
  if (offer.original_price && offer.price && offer.original_price > offer.price) node.append(el("span", "was", money(offer.original_price)));
  return node;
}

/** "Open": a 44px button-link to the store page (new tab); its full name says which. */
function openButton(url, store, name) {
  const link = storeLink(el("a", "btn row-open", t("open")), url);
  link.append(el("span", "visually-hidden", t("openName")(name, store)));
  return link;
}

/** A product photo on a grey tile (lazy, sized so nothing jumps while it loads; 320 px
    on sharp screens), or the category's line icon when there is no photo. */
function renderThumb(thumb, category) {
  const tile = el("div", "thumb");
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
  const show = last && last.kind === "none" && !cards.length;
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

// ===================================================================== //
// ===== Chat: one conversation with the agent =====
/** An empty trace of the agent's steps (the server sends the same shape with each stored
    answer: web/app.py trace_step). */
function emptyTrace() { return { catalog: null, live: null, tools: [], fallback: false }; }

/** Open the conversation the address names: ?q= starts a new one with that first
    message (the address becomes ?c=<thread>); ?c= loads a stored one (or shows the one
    already open, e.g. after visiting Browse). */
async function openConversation(params) {
  const q = params.get("q"), c = params.get("c");
  if (q) {
    stopTurn();
    conv = { thread: newThread(), turns: [], loaded: true, missing: false };
    history.replaceState(null, "", `/?${new URLSearchParams({ c: conv.thread })}`);
    renderChatAll();
    sendTurn(q);
  } else if (c !== conv.thread) {
    stopTurn();
    conv = { thread: c, turns: [], loaded: false, missing: false };
    renderChatAll();
    try {
      const data = await (await fetch(`/api/conversations/${encodeURIComponent(c)}`)).json();
      if (conv.thread !== c) return;  // another conversation was opened meanwhile
      conv.turns = data.turns.map(storedTurn);
      conv.missing = !data.turns.length;
    } catch (e) {
      conv.missing = true;
    }
    conv.loaded = true;
    renderChatAll();
    scrollThread(true);
  } else {
    renderChatAll();
  }
  loadConversations();
}

/** A stored turn (web/history.py) as the page's turn object. Turns stored before results
    were kept (2026-11-25) only have the answer's text. */
function storedTurn(row) {
  const r = row.result;
  const done = r || (row.answer ? { text: row.answer } : null);
  return {
    id: row.id, message: row.message || row.query, request: row.query, chips: (r && r.chips) || [],
    trace: (r && r.trace) || emptyTrace(), pending: [], running: false, started: 0,
    done, error: done ? null : t("noAnswer"), open: false,
  };
}

/** The turn still being answered, or null (one question at a time). */
function runningTurn() { return conv.turns.find((turn) => turn.running) || null; }

/** Send a message: a new turn, answered by GET /api/chat. request: the exact request to
    search (a removed chip, an answer to the agent's question); without it the server
    merges the message into the conversation's last request (agent/chat.py). Returns
    whether it was sent (not while another turn is being answered). */
function sendTurn(message, request = null) {
  message = message.trim();
  if (!message || runningTurn() || !conv.thread) return false;
  const turn = { id: null, message, request: null, chips: [], trace: emptyTrace(), pending: [],
    running: true, started: Date.now(), done: null, error: null, open: false };
  conv.turns.push(turn);
  conv.missing = false;
  renderChatAll();
  scrollThread(true);
  const params = new URLSearchParams({ thread: conv.thread, message });
  if (request) params.set("request", request);
  streamTurn(`/api/chat?${params}`, turn);
  // "Working… 12 s": only the timer text changes every second, not the whole turn.
  clearInterval(turnTimer);
  turnTimer = setInterval(() => {
    const node = document.querySelector(".turn.running .working-text");
    if (node) node.textContent = workingText(turn);
  }, 1000);
  return true;
}

/** Read one turn's event stream into its turn object, re-drawing the turn after each
    event. Events of a stream that was replaced are ignored. */
function streamTurn(url, turn) {
  const source = new EventSource(url);
  chatStream = source;
  const on = (name, handler) => source.addEventListener(name, (e) => {
    if (chatStream !== source) return;
    handler(JSON.parse(e.data));
    updateTurn(turn);
  });
  // What is searched: the message merged into the last request, as chips.
  on("request", (d) => { turn.request = d.text; turn.chips = d.chips || []; turn.id = d.history_id; renderTitle(); });
  on("agent_catalog", (d) => { turn.trace.catalog = d; });
  on("live", (d) => {
    turn.trace.live = { n: d.results.length, changed: d.changed, read: d.results.filter((r) => r.status === "ok").map((r) => r.url) };
  });
  on("tool_start", (d) => { turn.pending.push(d); });
  on("tool_done", (d) => {
    turn.pending = turn.pending.filter((p) => p.n !== d.n);
    turn.trace.tools.push({ name: d.name, by: d.by, status: d.status, detail: d.detail });
  });
  on("fallback", (d) => { turn.trace.fallback = d.code || true; });
  on("ai_done", (d) => {
    if (meta && d.ai_seconds) meta.ai_seconds = d.ai_seconds;
    turn.done = d;
    turn.trace = d.trace || turn.trace;
    finishTurn(turn);
    announce(d.pick ? `${d.pick.name}, ${money(d.pick.price)}, ${d.pick.store}` : plain(d.text));
    loadConversations();  // the sidebar shows the new (or updated) conversation
  });
  // Refused by the site's guards: a friendly line in place of the answer, not an error.
  on("busy", () => { turn.error = t("busy"); finishTurn(turn); announce(turn.error); });
  on("too_long", () => { turn.error = t("tooLong"); finishTurn(turn); announce(turn.error); });
  on("ai_error", () => { turn.error = t(hosted() ? "aiUnavailableCloud" : "aiUnavailable"); finishTurn(turn); announce(turn.error); });
  on("done", () => { source.close(); if (chatStream === source) chatStream = null; });
  // A broken connection: stop (EventSource would reconnect and run the model again).
  source.onerror = () => {
    source.close();
    if (chatStream !== source) return;
    chatStream = null;
    if (turn.running) { turn.error = t(hosted() ? "aiUnavailableCloud" : "aiUnavailable"); finishTurn(turn); updateTurn(turn); }
  };
}

/** A turn got its answer (or failed): stop its timer; its question's answers move to
    the bar above the composer on phones. */
function finishTurn(turn) {
  turn.running = false;
  turn.pending = [];
  clearInterval(turnTimer); turnTimer = null;
  renderBottomOptions();
  renderTitle();
}

/** Close the turn's stream (the server then stops the model); a turn still waiting says
    it stopped. */
function stopTurn() {
  if (chatStream) { chatStream.close(); chatStream = null; }
  const turn = runningTurn();
  if (turn) { turn.error = t("stopped"); finishTurn(turn); }
}

/** "Working… 12 s · usually about 35 s" (the median of the last answers: web/timings.py). */
function workingText(turn) {
  const usual = (meta && meta.ai_seconds) || 35;
  return t(hosted() ? "workingCloud" : "working")(Math.round((Date.now() - turn.started) / 1000), usual);
}

/** Everything of the chat screen: title, turns, sidebar, model name, links. */
function renderChatAll() {
  renderTitle();
  renderTurns();
  renderSidebar();
  renderBottomOptions();
}

/** The conversation's title ("RTX 5060, then laptops"), in the top bar and the tab. */
function renderTitle() {
  const title = conv.turns.length ? titleOf(conv.turns) : t("newChat");
  $("chat-title").textContent = title;
  $("chat-title").removeAttribute("lang");
  markLang($("chat-title"), title);
  if (view === "chat") document.title = `${title} · ${t("title")}`;
  // "Open in Browse": the last request, as a plain catalog search.
  const lastRequest = [...conv.turns].reverse().find((turn) => turn.request);
  $("open-browse").href = lastRequest ? `/browse?${new URLSearchParams({ q: lastRequest.request })}` : "/browse";
}

/** A conversation's title from its turns: the first request's words (or message), then
    each later change of computer kind: "RTX 5060, then laptops". */
function titleOf(turns) {
  const kindOf = (turn) => ((turn.chips || []).find((c) => c.kind === "kind") || {}).key || null;
  const first = turns[0];
  const words = ((first.chips || []).find((c) => c.kind === "terms") || {}).text;
  let title = words || first.message;
  let kind = kindOf(first);
  for (const turn of turns.slice(1)) {
    const next = kindOf(turn);
    if (next && next !== kind) {
      title += t("then")(t("kindMany")[next] || subcategoryName(next.split("/")[1]));
      kind = next;
    }
  }
  return title.length > 60 ? `${title.slice(0, 57)}…` : title;
}

/** All turns (or "Loading…" / "not in the history any more"). */
function renderTurns() {
  const list = $("turns");
  if (!conv.loaded) { list.replaceChildren(el("li", "chat-empty", t("loading"))); return; }
  if (conv.missing && !conv.turns.length) { list.replaceChildren(el("li", "chat-empty", t("notFound"))); return; }
  list.replaceChildren(...conv.turns.map(renderTurn));
}

/** Re-draw one turn in place (its stream changed it), keeping the view at the bottom when
    it was there. */
function updateTurn(turn) {
  const index = conv.turns.indexOf(turn);
  const node = $(`turn-${index}`);
  if (index < 0 || !node) return;
  const atBottom = nearBottom();
  const focusedSummary = document.activeElement && node.contains(document.activeElement) && document.activeElement.classList.contains("steps-summary");
  node.replaceWith(renderTurn(turn, index));
  if (focusedSummary) $(`turn-${index}`).querySelector(".steps-summary").focus();
  if (atBottom) scrollThread(true);  // it was at the end: follow the answer as it grows
}

/** Whether the conversation is scrolled (nearly) to its end. */
function nearBottom() {
  const thread = $("thread");
  return thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;
}

/** Scroll the conversation to its end (always=false: only if it is nearly there). */
function scrollThread(always) {
  const thread = $("thread");
  if (always || nearBottom()) thread.scrollTop = thread.scrollHeight;
}

/** One turn: the user's message, then the agent's: its steps folded into one line (a
    button unfolds them), "Working…" while it runs, the chips it searched for (when some
    carried over), and its answer. */
function renderTurn(turn, index) {
  const item = el("li", "turn" + (turn.running ? " running" : ""));
  item.id = `turn-${index}`;
  item.append(markLang(el("div", "msg-user", turn.message), turn.message));
  const agent = el("div", "msg-agent");

  // The steps, one line: "✓ Searched catalog · 22 found · 7 prices checked live  ›".
  const head = el("div", "agent-head");
  const avatar = el("span", "avatar");
  avatar.append(icon("chip"));
  const summary = el("button", "steps-summary");
  summary.type = "button";
  summary.setAttribute("aria-expanded", String(turn.open));
  summary.setAttribute("aria-controls", `steps-${index}`);
  if (!turn.running) summary.append(icon(turn.error && !turn.done ? "dash" : "check", `icon${turn.done ? " ok" : ""}`));
  // Two versions of the line: the full one, and "✓ N steps" for phones (app.css picks).
  const short = turn.running ? summaryText(turn) : t("summary").steps(stepsOf(turn).length);
  summary.append(el("span", "sum-full", summaryText(turn)), el("span", "sum-short", short),
                 icon("chevron-right", "icon chev"));
  summary.addEventListener("click", () => { turn.open = !turn.open; updateTurn(turn); });
  head.append(avatar, summary);
  const detail = el("div", "steps-detail");
  detail.id = `steps-${index}`;
  detail.hidden = !turn.open;
  detail.append(renderSteps(stepsOf(turn)));
  agent.append(head, detail);

  if (turn.running) {
    const working = el("div", "working");
    const bar = el("div", "progress");
    bar.setAttribute("aria-hidden", "true");
    working.append(el("p", "working-text", workingText(turn)), bar);
    agent.append(working);
  }
  // "Searching for: Laptop × RTX 5060 × ≤ 2,000 ₾ ×" when something carried over (or the
  // agent widened the search): each chip can be removed.
  const carried = turn.chips.some((c) => !c.new);
  if (turn.chips.length && ((index > 0 && carried) || (turn.done && turn.done.clarify))) agent.append(renderConstraints(turn));
  if (turn.done) agent.append(...renderAnswer(turn));
  else if (turn.error) agent.append(el("p", "answer error", turn.error));
  item.append(agent);
  return item;
}

/** The folded steps line, from the trace: what was searched, how many found, prices
    checked live, the web; or "no exact match · widened the search". While running: the
    step in progress. */
function summaryText(turn) {
  if (turn.running) {
    const steps = stepsOf(turn);
    const current = [...steps].reverse().find((s) => s.state === "running") || steps[steps.length - 1];
    return current ? current.text : t("flow").catalogRunning;
  }
  const s = t("summary"), trace = turn.trace, parts = [];
  const kind = (turn.chips.find((c) => c.kind === "kind") || {}).key;
  parts.push(kind ? s.searchedKind(t("kindMany")[kind] || subcategoryName(kind.split("/")[1])) : s.searched);
  if (turn.done && turn.done.clarify) {
    parts.push(s.noExact, s.widened);
  } else {
    if (trace.catalog) parts.push(s.found(trace.catalog.total));
    if (trace.live && trace.live.n) parts.push(s.live(trace.live.n));
    const webCall = trace.tools.find((x) => x.name === "search_web");
    if (webCall) parts.push(webCall.status === "ok" ? s.web(webCall.detail.count) : s.webNone);
    if (trace.fallback) parts.push(s.fallback);
  }
  return parts.join(" · ");
}

/** The agent's steps as data: [{text, state: ok | none | running}]. ok = found something
    (a check icon), none = found nothing (a dash), running = still going ("…"). */
function stepsOf(turn) {
  const f = t("flow"), trace = turn.trace, steps = [];
  if (trace.catalog) steps.push({ text: f.catalog(trace.catalog.total), state: trace.catalog.total ? "ok" : "none" });
  else if (turn.running) steps.push({ text: f.catalogRunning, state: "running" });
  if (trace.live) steps.push({ text: f.live(trace.live.n, trace.live.changed), state: trace.live.read.length ? "ok" : "none" });
  else if (turn.running && trace.catalog && trace.catalog.total) steps.push({ text: f.liveRunning(Math.min(5, trace.catalog.total)), state: "running" });
  for (const d of trace.tools) {  // the model's tool calls (and code's guardrail search)
    if (d.name === "search_web") steps.push(d.status === "ok" ? { text: f.web(d.detail.count), state: "ok" } : { text: f.webNone, state: "none" });
    else if (d.name === "search_catalog" && d.status === "ok") steps.push({ text: f.again(d.detail.shown), state: d.detail.shown ? "ok" : "none" });
    else if (d.name === "check_price" && d.status !== "refused") steps.push({ text: f.price(d.detail.store || hostOf(d.detail.url)), state: d.status === "ok" ? "ok" : "none" });
  }
  for (const p of turn.pending) {
    steps.push({ text: p.name === "search_web" ? f.webRunning : p.name === "check_price" ? f.priceRunning(hostOf(p.args.url)) : f.againRunning, state: "running" });
  }
  const simple = trace.fallback === "model_error" ? f.fallbackError : f.fallback;
  if (turn.done) steps.push({ text: trace.fallback ? simple : f.picked, state: "ok" });
  else if (turn.running && trace.live && !turn.pending.length) steps.push({ text: f.thinking, state: "running" });
  return steps;
}

/** The steps as an ordered list in 12px mono: "✓ Catalog · 14 found → ✓ 5 prices checked
    live · 0 changed → – Web · nothing usable → ✓ Picked". */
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

/** A chip's label: "Laptop", "RTX 5060", "≤ 2,000 ₾" (≈ for "around"). */
function chipLabel(chip) {
  if (chip.kind === "kind") return cap(t("kindOne")[chip.key] || subcategoryName(chip.key.split("/")[1]));
  if (chip.kind === "budget") return `${chip.intent === "around" ? "≈" : "≤"} ${budgetText(chip.amount)}`;
  return chip.text;
}

/** "Searching for [Laptop ×] [RTX 5060 ×] [≤ 2,000 ₾ ×]": the new chip filled, the
    carried ones white, and a line saying what carried over. Removing a chip asks again
    without it (the exact request: the other chips' words). */
function renderConstraints(turn) {
  const box = el("div", "constraints");
  const row = el("div", "constraints-row");
  row.append(el("span", "constraints-label", t("searchingFor")));
  const busy = !!runningTurn();
  for (const chip of turn.chips) {
    const label = chipLabel(chip);
    const node = markLang(el("span", "cchip" + (chip.new ? " new" : "")), label);
    node.append(el("span", chip.kind === "budget" ? "mono" : null, label));
    const remove = el("button");
    remove.type = "button";
    remove.setAttribute("aria-label", t("removeChip")(label));
    remove.disabled = busy || turn.chips.length < 2;  // something must stay to search for
    remove.append(icon("x"));
    remove.addEventListener("click", () => {
      const rest = turn.chips.filter((c) => c !== chip).map((c) => c.text).join(" ");
      sendTurn(t("without")(label), rest);
    });
    node.append(remove);
    row.append(node);
  }
  box.append(row);
  const carried = turn.chips.filter((c) => !c.new).map((c) => (c.kind === "budget" ? t("theBudget") : chipLabel(c)));
  if (carried.length) {
    const list = carried.length > 1 ? `${carried.slice(0, -1).join(", ")}${t("and")}${carried[carried.length - 1]}` : carried[0];
    box.append(el("p", "note", t("carried")(cap(list))));
  }
  return box;
}

/** The agent's answer: its sentence (the pick's name in bold), the pick and its
    alternative as cards, "See all N matches →"; or, when nothing fit the budget, the two
    closest options and a question with answers (agent/clarify.py). */
function renderAnswer(turn) {
  const d = turn.done, parts = [];
  const read = (turn.trace.live && turn.trace.live.read) || [];
  if (d.clarify) {
    const c = d.clarify, words = t("clarify");
    const one = t("kindOne")[c.kind] || subcategoryName(c.kind.split("/")[1]);
    const many = t("kindMany")[c.kind] || one;
    const budget = budgetText(c.amount);
    parts.push(markLang(el("p", "answer", words.text(one, many, c.terms, budget, money(c.from_price))), c.terms));
    const pair = el("div", "pcards");
    if (c.keep_terms) pair.append(productCard(c.keep_terms, words.keepTerms(c.terms), false, read));
    if (c.keep_budget) pair.append(productCard(c.keep_budget, words.keepBudget(budget, c.weaker), false, read));
    parts.push(pair, el("p", "question", words.question(c.terms, budget)), renderOptions(turn));
    return parts;
  }
  parts.push(answerText(d));
  if (d.pick) {
    const pair = el("div", "pcards");
    pair.append(productCard(d.pick, pickLabel(d.pick), true, read));
    const alt = d.pick.alternative;
    if (alt) {
      const saving = alt.saving !== null && alt.saving !== undefined ? money(alt.saving) : "";
      pair.append(productCard(alt, alt.kind === "value" ? t("altLabel").value(saving, alt.share) : t("altLabel").cheaper(saving), false, read));
    }
    parts.push(pair);
  }
  if (d.total && turn.request) {
    const all = el("a", "see-all", t("seeAll")(d.total));
    all.href = `/browse?${new URLSearchParams({ q: turn.request })}`;
    all.dataset.nav = "";
    parts.push(all);
  }
  return parts;
}

/** The answer sentence, written by code from the catalog (agent/graph.py), without "[n]",
    with the pick's name in bold. */
function answerText(d) {
  const text = plain(d.text);
  const para = markLang(el("p", "answer"), text);
  const name = d.pick && d.pick.name;
  const at = name ? text.indexOf(name) : -1;
  if (at < 0) { para.textContent = text; return para; }
  para.append(text.slice(0, at), el("strong", null, name), text.slice(at + name.length));
  return para;
}

/** The pick card's label, from the reason code the facts support. */
function pickLabel(p) {
  const labels = t("labels");
  if (p.web) return labels.web;
  if (p.over !== null && p.over !== undefined) return labels.over;
  if (p.reason === "budget_cheapest") return labels.budget_cheapest;
  if (p.reason.startsWith("budget_")) return labels.budget;
  return labels[p.reason] || labels.best_match;
}

/** One product as a chat card: photo, label, name (a link), store with its price marker,
    the price, Open. best: the pick (an ink border). read: the store pages read live. */
function productCard(p, label, best, read) {
  const card = el("article", "pcard" + (best ? " best" : ""));
  card.append(renderThumb(p.thumb, p.category));
  const body = el("div", "pcard-body");
  body.append(el("p", "pcard-label", label), storeLink(markLang(el("a", "pcard-name", p.name), p.name), p.url));
  const live = !p.web && (p.checked || read.includes(p.url));
  const metaLine = el("p", "pcard-meta");
  const marker = p.web ? el("span", "marker unverified", t("webPrice"))
    : live && p.in_stock === false ? el("span", "marker unverified", t("outNow"))
    : el("span", `marker ${live ? "live" : "unverified"}`, live ? t("livePrice") : t("catalogPrice"));
  metaLine.append(el("span", null, p.store), marker);
  body.append(metaLine);
  const foot = el("div", "pcard-foot");
  foot.append(el("span", `price${live ? "" : " muted"}`, money(p.price)), openButton(p.url, p.store, p.name));
  card.append(body, foot);
  return card;
}

/** The answers to the agent's question, as chips: each runs its exact request. */
function renderOptions(turn) {
  const box = el("div", "options");
  const c = turn.done.clarify, words = t("clarify");
  const budget = budgetText(c.amount);
  for (const option of c.options) {
    const text = option.key === "raise_budget" ? words.raise_budget(c.terms)
      : option.key === "keep_budget" ? words.keep_budget(budget) : words.chip_ok(option.chip);
    const chip = markLang(el("button", "chip", text), text);
    chip.type = "button";
    chip.disabled = !!runningTurn();
    chip.addEventListener("click", () => sendTurn(text, option.request));
    box.append(chip);
  }
  return box;
}

/** Phones: the latest question's answers sit above the composer (not in the turn). */
function renderBottomOptions() {
  const box = $("bottom-options");
  const lastTurn = conv.turns[conv.turns.length - 1];
  if (lastTurn && lastTurn.done && lastTurn.done.clarify && view === "chat") {
    box.replaceChildren(...renderOptions(lastTurn).children);
  } else {
    box.replaceChildren();
  }
}

// ===== Conversations: the sidebar and the history drawer =====
/** GET /api/conversations, then re-draw the lists that show them. */
async function loadConversations() {
  try {
    convList = (await (await fetch("/api/conversations")).json()).items;
  } catch (e) {
    convList = [];
  }
  renderSidebar();
  if (!$("history-drawer").hidden) renderDrawer();
}

/** "Today" / "Yesterday" / "Earlier" for a time (the viewer's own calendar days). */
function dayGroup(iso) {
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(new Date()) - day(new Date(iso))) / 86400000);  // ms per day
  return days <= 0 ? "today" : days === 1 ? "yesterday" : "earlier";
}

/** The sidebar: conversations grouped by day, the open one marked. */
function renderSidebar() {
  const box = $("conversations");
  const groups = { today: [], yesterday: [], earlier: [] };
  for (const item of convList) if (item.turns.length) groups[dayGroup(item.updated_at)].push(item);
  const parts = [];
  for (const key of ["today", "yesterday", "earlier"]) {
    if (!groups[key].length) continue;
    parts.push(el("h2", "conv-group", t(key)));
    const list = el("ul", "conv-list");
    for (const item of groups[key]) {
      const title = titleOf(item.turns);
      const link = markLang(el("a", "conv-link", title), title);
      link.href = `/?${new URLSearchParams({ c: item.thread })}`;
      link.dataset.nav = "";
      if (item.thread === conv.thread) link.setAttribute("aria-current", "page");
      const li = el("li");
      li.append(link);
      list.append(li);
    }
    parts.push(list);
  }
  box.replaceChildren(...parts);
}

/** The History drawer (Home and Browse): conversations with their time; × deletes one. */
function renderDrawer() {
  const list = $("drawer-list");
  $("drawer-clear").hidden = !convList.length;
  if (!convList.length) { list.replaceChildren(el("li", "empty-note", t("historyEmpty"))); return; }
  const format = new Intl.RelativeTimeFormat(locale(), { numeric: "auto" });
  list.replaceChildren(...convList.map((item) => {
    const row = el("li", "history-item");
    const title = titleOf(item.turns);
    const open = el("a", "history-open");
    open.href = `/?${new URLSearchParams({ c: item.thread })}`;
    open.dataset.nav = "";
    open.append(markLang(el("span", "history-query", title), title));
    const minutes = Math.round((Date.now() - Date.parse(item.updated_at)) / 60000);
    const when = minutes < 60 ? format.format(-minutes, "minute") : minutes < 1440 ? format.format(-Math.round(minutes / 60), "hour")
      : format.format(-Math.round(minutes / 1440), "day");
    open.append(el("span", "history-meta", when));
    const remove = el("button", "icon-btn history-delete");
    remove.type = "button";
    remove.setAttribute("aria-label", t("deleteEntry"));
    remove.append(icon("x"));
    remove.addEventListener("click", async () => {
      await fetch(`/api/conversations/${encodeURIComponent(item.thread)}`, { method: "DELETE" });
      loadConversations();
    });
    row.append(open, remove);
    return row;
  }));
}

/** "History" in the header (Home, Browse): the conversations in a drawer. */
function openHistory() {
  lastFocus = document.activeElement;
  $("history-drawer").hidden = false;
  $("backdrop").hidden = false;
  renderDrawer();
  loadConversations();
  $("drawer-close").focus();
}

async function clearHistory() {
  if (!window.confirm(t("clearConfirm"))) return;
  await fetch("/api/history", { method: "DELETE" });
  loadConversations();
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

/** The conversations sheet (phones): the sidebar slides in over the chat. */
function setSidebarOpen(open) {
  if (open) lastFocus = document.activeElement;
  $("chat-app").classList.toggle("side-open", open);
  $("menu-open").setAttribute("aria-expanded", String(open));
  $("backdrop").hidden = !open;
  if (open) $("menu-close").focus();
  else if (lastFocus) lastFocus.focus();
}

/** Close whatever is open over the page; refocus=true returns the focus to what opened it. */
function closeOverlays(refocus = true) {
  const wasOpen = !$("history-drawer").hidden || $("chat-app").classList.contains("side-open") || $("filters-col").classList.contains("open");
  setNavOpen(false);
  $("history-drawer").hidden = true;
  $("backdrop").hidden = true;
  $("chat-app").classList.remove("side-open");
  $("menu-open").setAttribute("aria-expanded", "false");
  $("filters-col").classList.remove("open");
  $("filters-open").setAttribute("aria-expanded", "false");
  if (refocus && wasOpen && lastFocus) lastFocus.focus();
}

/** Phones: open or close the header's menu (Browse, History, language). */
function setNavOpen(open) {
  document.querySelector(".site-header").classList.toggle("menu-open", open);
  $("nav-toggle").setAttribute("aria-expanded", String(open));
}

// ===== Home =====
/** The example chips: each asks the agent (they all return real matches: eval chips). */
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
  showSuggestion(result, domain);
  if (result.status === "checking") {
    $("suggest-domain").value = "";
    followSuggestion(result.domain);
  }
}

/** The pop-up for a suggestion's state: blue = being checked, green = added or already
    ours, red = not added or not sent. */
function showSuggestion(result, typed) {
  const message = t("suggestStatus")[result.status] || t("suggestStatus").error;
  const kind = { checking: "info", added: "success", known: "success" }[result.status] || "error";
  toast(message(result.domain || typed, result), kind);
}

/** Ask the server every 5 s how the check is going (web/suggest.py), up to 10 minutes,
    and show the result as a second pop-up once it is known. */
async function followSuggestion(domain) {
  for (let i = 0; i < 120; i++) {
    await new Promise((done) => setTimeout(done, 5000));
    let state;
    try {
      state = await (await fetch(`/api/suggest-store/${encodeURIComponent(domain)}`)).json();
    } catch (e) {
      continue;  // a network blip: ask again next time
    }
    if (state.status === "added" || state.status === "failed") {
      showSuggestion(state, domain);
      return;
    }
  }
}

/** A pop-up message at the bottom of the screen (info, success or error): an icon, the
    text and a bar that runs out before it closes (TOAST_MS; a click closes it at once).
    Read out by screen readers (role="status"; errors role="alert"). */
const TOAST_MS = 6000;
function toast(text, kind = "info") {
  const box = el("div", `toast toast-${kind}`);
  box.setAttribute("role", kind === "error" ? "alert" : "status");
  box.style.setProperty("--toast-ms", `${TOAST_MS}ms`);
  const mark = el("span", "toast-icon");
  mark.append(icon({ info: "info", success: "check", error: "x" }[kind]));
  box.append(mark, el("span", "toast-text", text), el("span", "toast-bar"));
  const close = () => box.remove();
  box.addEventListener("click", close);
  $("toasts").append(box);
  setTimeout(close, TOAST_MS);
}

// ===== Events =====
function bindEvents() {
  // Searches: Home's big box (asks the agent), the header's box (Browse).
  $("home-search").addEventListener("submit", (e) => { e.preventDefault(); freshSearch($("home-q").value); });
  $("header-search").addEventListener("submit", (e) => { e.preventDefault(); freshSearch($("hq").value); });

  // Links inside the page (logo, Browse, Ask the agent, conversations, category chips):
  // no reload. A modified click (new tab, new window) is left to the browser.
  document.addEventListener("click", (e) => {
    const link = e.target.closest("a[data-nav], #nav-ask, #ask-agent, #open-browse");
    if (!link || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const url = new URL(link.href);
    navigate(url.pathname + url.search);
  });

  // Browse filters: a change searches again.
  $("filters").addEventListener("change", () => runSearch());
  $("filters").addEventListener("submit", (e) => { e.preventDefault(); runSearch(); });
  // Reset: a clean start, the whole catalog: the search words go too (keeping them
  // looked like a page refresh), along with every filter.
  $("reset-filters").addEventListener("click", () => {
    $("hq").value = "";
    document.querySelectorAll('input[name="category"]').forEach((r) => { r.checked = r.value === ""; });
    document.querySelectorAll('input[name="store"]').forEach((c) => { c.checked = false; });
    $("min-price").value = ""; $("max-price").value = "";
    $("in-stock").checked = true;
    runSearch();
  });
  $("more-stores").addEventListener("click", () => { showAll.stores = !showAll.stores; renderFilters(); });
  $("sort").addEventListener("change", () => runSearch());
  $("load-more").addEventListener("click", loadMore);
  // Grid or list, remembered.
  document.querySelectorAll(".view-toggle button").forEach((b) => b.addEventListener("click", () => {
    layout = b.dataset.layout;
    try { localStorage.setItem("layout", layout); } catch (e) { /* private mode */ }
    document.querySelectorAll(".view-toggle button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    renderList();
  }));

  // Language (header and sidebar), history, sheets.
  document.querySelectorAll(".lang-toggle button").forEach((b) => b.addEventListener("click", () => setLanguage(b.dataset.lang, true)));
  $("nav-history").addEventListener("click", () => { setNavOpen(false); openHistory(); });
  $("nav-toggle").addEventListener("click", () => setNavOpen($("nav-toggle").getAttribute("aria-expanded") !== "true"));
  // A click outside the open menu closes it.
  document.addEventListener("click", (e) => { if (!e.target.closest(".site-header")) setNavOpen(false); });
  $("drawer-close").addEventListener("click", () => closeOverlays());
  $("drawer-clear").addEventListener("click", clearHistory);
  $("backdrop").addEventListener("click", () => closeOverlays());
  $("filters-open").addEventListener("click", () => setFiltersOpen(true));
  $("filters-close").addEventListener("click", () => setFiltersOpen(false));
  $("filters-done").addEventListener("click", () => setFiltersOpen(false));
  $("menu-open").addEventListener("click", () => setSidebarOpen(true));
  $("menu-close").addEventListener("click", () => setSidebarOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeOverlays(); });

  // The composer: Enter sends, Shift+Enter is a new line; it grows with its text.
  const input = $("chat-input");
  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    if (sendTurn(input.value)) { input.value = ""; grow(); }  // kept while another answer runs
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("composer").requestSubmit(); }
  });
  const grow = () => { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 160)}px`; };
  input.addEventListener("input", grow);
  $("suggest-form").addEventListener("submit", suggestStore);

  phone.addEventListener("change", composerPlaceholder);  // a rotated phone, a resized window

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
  setLanguage(lang);
  show();
  if (!meta && view === "browse") showMessage(t("serverDown"), true);
}

document.addEventListener("DOMContentLoaded", init);
