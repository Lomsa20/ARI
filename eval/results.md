# Search evaluation

Run 2026-11-22 19:31 UTC: **38/40** queries with an expected product in the top 5 (hit rate 95%), MRR 0.95, 0 empty answers, 0 budget violations.

| Type | Queries | Hits | Hit rate |
|---|---:|---:|---:|
| budget | 4 | 4 | 100% |
| chip | 8 | 8 | 100% |
| code | 5 | 5 | 100% |
| exact | 2 | 2 | 100% |
| georgian | 6 | 6 | 100% |
| misspelled | 8 | 8 | 100% |
| vague | 7 | 5 | 71% |

| Query | Type | Hit | Rank | Answer | Did you mean | First result |
|---|---|---|---:|---|---|---|
| arduno uno | misspelled | yes | 1 | match | arduino uno | Arduino Uno+usb (137) |
| transistr | misspelled | yes | 1 | match | transistor | ბიპოლარური NPN ტრანზისტორი TIP142T (4571) |
| procesor ryzen 5 | misspelled | yes | 1 | match | processor ryzen 5 | AMD Ryzen 5 5600GT Tray 5 GHz |
| monitr 27 inch | misspelled | yes | 1 | match | monitor 27 inch | Monitor Acer EK1 UM.HE1EE.E02 27 inch - 419 Gel / Megatechni |
| kingstn ssd | misspelled | yes | 1 | match | kingston ssd | Kingston Dual Portable SSD 2TB Red |
| hdmi cabel | misspelled | yes | 1 | match | hdmi cable | HDMI-4k-Cable-3m |
| wirless mouse logitec | misspelled | yes | 1 | match | wireless mouse logitec | Logitech M171 — Mouse, 2.4 GHz wireless, 1000 DPI, Blue |
| კლავიატრა | misspelled | yes | 1 | match | კლავიატურა | მაუსის და კლავიატურის ხალიჩა |
| rtx4060 | code | yes | 1 | match |  | Laptop Lenovo LOQ 83GS00K0RK (i5-12450HX/RTX4060/16GB/1TB) - |
| RTX 5060 | code | yes | 1 | match |  | ASUS Dual GeForce RTX 5060 Ti 8GB GDDR7 OC |
| rtx5070ti | code | yes | 1 | match |  | T-Rex 9 White Intel Core i9-14900KF RTX 5070 TI 16GB ASUS PR |
| esp-32 | code | yes | 1 | exact |  | Module AR0859 ESP32 DEVELOPMENT POWER USB BOARD 38PIN |
| i5 14400f | code | yes | 1 | match |  | Intel Core i5-14400F — 10C/16T, 4.7 GHz, 20MB, LGA1700 |
| cheap graphics card for gaming | vague | yes | 1 | match |  | ASUS Dual GeForce RTX 3050 6GB GDDR6 OC |
| something to charge my phone | vague | **no** | - | match |  | Skinarma Saido Mag Charge Apple iPhone 17 Black |
| wireless mouse for office | vague | yes | 1 | match |  | Dell Mouse-WM126 — Vertical Mouse, 2.4 GHz wireless, 1000 DP |
| laptop for programming | vague | yes | 1 | match |  | Laptop Lenovo Ideapad Slim 3 82X700D6RK (i3-1315U/8GB/512GB) |
| temperature sensor for arduino | vague | yes | 1 | match |  | Venz R7048 Temperature and Humidity Sensor |
| speakers for my computer | vague | yes | 1 | match |  | Edifier QD35 Computer Speakers, 40 W, White |
| fast storage for a gaming pc | vague | **no** | - | match |  | Aspor GaN 65W Fast Charger / Shop Online |
| ვიდეო ბარათი | georgian | yes | 1 | match |  | ASUS GTS 450 1GB |
| პროცესორი | georgian | yes | 1 | match |  | მიკროპროცესორი STM32 F030C8T6 (37630) |
| ტრანზისტორი | georgian | yes | 1 | match |  | ტრანზისტორი TIP120 (97164) |
| არდუინო | georgian | yes | 1 | match |  | არდუინოს ნაკრები (39 კომპონენტი) (86885) |
| hdmi კაბელი | georgian | yes | 1 | match |  | HDMI / micro-HDMI / mini-HDMI კაბელი |
| უსადენო ყურსასმენი | georgian | yes | 1 | match |  | Lenovo HE05 უსადენო ყურსასმენი |
| RTX 5060 under 2000 GEL | budget | yes | 1 | match |  | ASUS Dual GeForce RTX 5060 OC 8GB GDDR7 |
| 27 inch monitor under 600 GEL | budget | yes | 1 | match |  | Monitor Acer EK1 UM.HE1EE.E02 27 inch - 419 Gel / Megatechni |
| wifi router 150 ლარამდე | budget | yes | 1 | match |  | TOPLINK HW55 4G Wifi Router სიმ ბართიანი როუტერი |
| budget 1TB NVMe SSD for a laptop under 300 GEL | budget | yes | 1 | closest |  | Netac NV3000-Q 512 GB — M.2 2280 NVMe SSD, PCIe 3.0, 3000 MB |
| KF568C34BWEAK2-32 | exact | yes | 1 | exact |  | Kingston FURY Beast White RGB 32GB (2x16GB) DDR5 6800MHz |
| DHT11 | exact | yes | 1 | exact |  | ტემპერატურა/ტენიანობის სენსორი DHT11 (431) |
| Arduino Uno | chip | yes | 1 | match |  | Arduino Uno+usb (137) |
| RTX 5060 under 2000 GEL | chip | yes | 1 | match |  | ASUS Dual GeForce RTX 5060 OC 8GB GDDR7 |
| ვიდეო ბარათი 2000 ლარამდე | chip | yes | 1 | match |  | ASUS GTS 450 1GB |
| HDMI კაბელი | chip | yes | 1 | match |  | HDMI / micro-HDMI / mini-HDMI კაბელი |
| BC547 transistor | chip | yes | 1 | exact |  | ბიპოლარური NPN ტრანზისტორი BC547 (4814) |
| უსადენო მაუსი | chip | yes | 1 | match |  | უსადენო ოპტიკური მაუსი თხელი საოფისე |
| 27 inch monitor under 600 GEL | chip | yes | 1 | match |  | Monitor Acer EK1 UM.HE1EE.E02 27 inch - 419 Gel / Megatechni |
| ESP32 | chip | yes | 1 | exact |  | Module AR0859 ESP32 DEVELOPMENT POWER USB BOARD 38PIN |
