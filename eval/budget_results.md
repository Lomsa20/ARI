# Budget-aware picking evaluation

`higgs eval-budget` runs eval/budget_queries.yaml through the budget rule
(search/budget.py) and writes the table below the markers. The notes here are written by
hand: would a person agree with the pick? (2026-11-23, after itworks.ge and pclion.ge
were added.)

| Query | Agree? | Why |
|---|---|---|
| best GPU under 2000 GEL | Yes | RX 6900 XT (score 137) is the fastest card that fits; the RTX 3070 at 1,050 ₾ is a fair "best value" (82% of the speed for 850 ₾ less). A buyer who wants DLSS or a warranty-fresh card might still choose a new RTX 5060 Ti. |
| RTX under 700$ | Yes | 700 $ = 1,815 ₾; "RTX" keeps it to NVIDIA; the RTX 3070 Ti (119) wins, and the RTX 5060 Ti 16GB (116) is within 5%, so the cheaper card wins by the rule. |
| საუკეთესო ვიდეო ბარათი 1500 ლარამდე | Yes | Same reasoning within 1,500 ₾. |
| cheapest GPU | Partly | The 70 ₾ GTX 550 Ti is the cheapest real GPU, but it is from 2011: a person would want that said. |
| processor for 300 euro | Yes | 300 € = 853 ₾; the Core Ultra 5 245KF (525 ₾) is the fastest CPU that fits (PassMark multi-thread); a gamer might prefer a Ryzen 7 7800X3D, which PassMark ranks lower. |

<!-- budget-eval:start -->
| Query | Intent | Budget (GEL) | Best within budget | Best value | Answer |
|---|---|---:|---|---|---|
| best GPU under 2000 GEL | best_within | 2000.0 | MSI Radeon RX 6900 XT GAMING X TRIO 16G, 1,900 ₾, gamers.ge | ASUS TUF Gaming RTX 3070 8GB, 1,050 ₾, pclion.ge | Best within your budget: MSI Radeon RX 6900 XT GAMING X TRIO 16G, 1,900.00 ₾ at gamers.ge. It has the highest performance score within your budget (Radeon RX 6900 XT = 137; GeForce RTX 4060 = 100). Best value: ASUS TUF Gaming RTX 3070 8GB, 1,050.00 ₾ at pclion.ge: 850.00 ₾ cheaper for 82% of the performance. |
| RTX under 700$ | best_within | 1814.82 | ASUS ROG Strix RTX 3070 Ti 8GB OC, 1,250 ₾, pclion.ge | ASUS TUF Gaming RTX 3070 8GB, 1,050 ₾, pclion.ge | 700 $ ≈ 1,814.82 ₾ (National Bank of Georgia rate of 2026-11-21). Best within your budget: ASUS ROG Strix RTX 3070 Ti 8GB OC, 1,250.00 ₾ at pclion.ge. It has the highest performance score within your budget (GeForce RTX 3070 Ti = 119; GeForce RTX 4060 = 100). Best value: ASUS TUF Gaming RTX 3070 8GB, 1,050.00 ₾ at pclion.ge: 200.00 ₾ cheaper for 95% of the performance. |
| საუკეთესო ვიდეო ბარათი 1500 ლარამდე | best_within | 1500.0 | ASUS ROG Strix RTX 3070 Ti 8GB OC, 1,250 ₾, pclion.ge | ASUS TUF Gaming RTX 3070 8GB, 1,050 ₾, pclion.ge | საუკეთესო თქვენს ბიუჯეტში: ASUS ROG Strix RTX 3070 Ti 8GB OC, 1,250.00 ₾, pclion.ge. თქვენს ბიუჯეტში მას აქვს ყველაზე მაღალი წარმადობის ქულა (GeForce RTX 3070 Ti = 119; GeForce RTX 4060 = 100). საუკეთესო ფასი/ხარისხი: ASUS TUF Gaming RTX 3070 8GB, 1,050.00 ₾, pclion.ge: 200.00 ₾-ით იაფია და აქვს წარმადობის 95%. |
| cheapest GPU | cheapest | - | Sparkle GeForce GTX 550 Ti 1GB, 70 ₾, gamers.ge | - | Cheapest: Sparkle GeForce GTX 550 Ti 1GB, 70.00 ₾ at gamers.ge. |
| processor for 300 euro | best_within | 852.69 | Intel Core Ultra 5 245KF 14-Core, 14-Thread Deskto, 525 ₾, itworks.ge | - | 300 € ≈ 852.69 ₾ (National Bank of Georgia rate of 2026-11-21). Best within your budget: Intel Core Ultra 5 245KF 14-Core, 14-Thread Desktop Processor, 5.2 Ghz, LGA 1851 (Tray), 525.00 ₾ at itworks.ge. It has the highest performance score within your budget (Intel Core Ultra 5 245KF = 200; AMD Ryzen 5 5600 = 100). |
<!-- budget-eval:end -->
