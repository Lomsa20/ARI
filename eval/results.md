# Search evaluation

Run 2026-11-23 21:06 UTC: **38/40** queries with an expected product in the top 5 (hit rate 95%), MRR 0.95, 0 empty answers, 0 budget violations.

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
| transistr | misspelled | yes | 1 | match | transistor | Transistor 2N3904 |
| procesor ryzen 5 | misspelled | yes | 1 | match | processor ryzen 5 | AMD Ryzen 5 7500F 6-Core, 12-Thread Desktop Processor, 5 Ghz |
| monitr 27 inch | misspelled | yes | 1 | match | monitor 27 inch | Monitor Acer Nitro UM.HQ1EE.303 180Hz 27 inch - 579 Gel / Me |
| kingstn ssd | misspelled | yes | 1 | match | kingston ssd | Kingston Dual Portable SSD 2TB Red |
| hdmi cabel | misspelled | yes | 1 | match | hdmi cable | HDMI Cable |
| wirless mouse logitec | misspelled | yes | 1 | match | wireless mouse logitec | Logitech M185 — Mouse, 2.4 GHz wireless, 1000 DPI, Red |
| კლავიატრა | misspelled | yes | 1 | match | კლავიატურა | დასაკეცი ბლუთუზ კლავიატურა სენსორით / Ultra Slim Folding Key |
| rtx4060 | code | yes | 1 | match |  | MSI GeForce RTX 4060 Ti VENTUS 2X BLACK 16G OC |
| RTX 5060 | code | yes | 1 | match |  | Asus RTX 5060Ti Prime OC 16GB |
| rtx5070ti | code | yes | 1 | match |  | T-Rex 9 White Intel Core i9-14900KF RTX 5070 TI 16GB ASUS PR |
| esp-32 | code | yes | 1 | exact |  | Module AR0859 ESP32 DEVELOPMENT POWER USB BOARD 38PIN |
| i5 14400f | code | yes | 1 | match |  | Intel Core I5-14400F 4.7GHz |
| cheap graphics card for gaming | vague | yes | 1 | match |  | EVGA SSC ACX 3.0 GAMING GeForce GTX 1060 3GB |
| something to charge my phone | vague | **no** | - | match |  | Skinarma Saido Mag Charge Apple iPhone 17 Black |
| wireless mouse for office | vague | yes | 1 | match |  | Defender Wireless Mouse Datum MM-285 უსადენო მაუსი |
| laptop for programming | vague | yes | 1 | match |  | Acer TravelMate TMB118-M-C6JP |
| temperature sensor for arduino | vague | yes | 1 | match |  | --SH54 TEMPERATURE SENSOR 10K -50 +300'C |
| speakers for my computer | vague | yes | 1 | match |  | Edifier R12U Computer Speakers, 4 W, Red |
| fast storage for a gaming pc | vague | **no** | - | match |  | Aspor GaN 65W Fast Charger / Shop Online |
| ვიდეო ბარათი | georgian | yes | 1 | match |  | ASUS GTS 450 1GB |
| პროცესორი | georgian | yes | 1 | match |  | მიკროპროცესორი STM32 F030C8T6 (37630) |
| ტრანზისტორი | georgian | yes | 1 | match |  | ტრანზისტორი TIP120 (97164) |
| არდუინო | georgian | yes | 1 | match |  | არდუინოს ნაკრები (39 კომპონენტი) (86885) |
| hdmi კაბელი | georgian | yes | 1 | match |  | HDMI / micro-HDMI / mini-HDMI კაბელი |
| უსადენო ყურსასმენი | georgian | yes | 1 | match |  | USAMS YG23 უსადენო ყურსასმენი |
| RTX 5060 under 2000 GEL | budget | yes | 1 | match |  | Zotac RTX 5060Ti Twin Edge 8GB |
| 27 inch monitor under 600 GEL | budget | yes | 1 | match |  | Monitor Acer EK1 UM.HE1EE.E02 27 inch - 419 Gel / Megatechni |
| wifi router 150 ლარამდე | budget | yes | 1 | match |  | TOPLINK HW55 4G Wifi Router სიმ ბართიანი როუტერი |
| budget 1TB NVMe SSD for a laptop under 300 GEL | budget | yes | 1 | closest |  | 1TB HDD |
| KF568C34BWEAK2-32 | exact | yes | 1 | exact |  | Kingston FURY Beast White RGB 32GB (2x16GB) DDR5 6800MHz |
| DHT11 | exact | yes | 1 | exact |  | ტემპერატურა/ტენიანობის სენსორი DHT11 (431) |
| Arduino Uno | chip | yes | 1 | match |  | Arduino Uno+usb (137) |
| RTX 5060 under 2000 GEL | chip | yes | 1 | match |  | Zotac RTX 5060Ti Twin Edge 8GB |
| ვიდეო ბარათი 2000 ლარამდე | chip | yes | 1 | match |  | ASUS GTS 450 1GB |
| HDMI კაბელი | chip | yes | 1 | match |  | HDMI / micro-HDMI / mini-HDMI კაბელი |
| BC547 transistor | chip | yes | 1 | exact |  | ბიპოლარური NPN ტრანზისტორი BC547 (4814) |
| უსადენო მაუსი | chip | yes | 1 | match |  | Defender Wireless Mouse Datum MM-285 უსადენო მაუსი |
| 27 inch monitor under 600 GEL | chip | yes | 1 | match |  | Monitor Acer EK1 UM.HE1EE.E02 27 inch - 419 Gel / Megatechni |
| ESP32 | chip | yes | 1 | exact |  | Module AR0859 ESP32 DEVELOPMENT POWER USB BOARD 38PIN |
