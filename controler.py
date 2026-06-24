import socket
import struct
import threading
import time
import paho.mqtt.client as mqtt
import json
import datetime

class CentralController:
    def __init__(self):

        # Cuvamo sve senzore u 'self.uredjaji'
        # uuid je kljuc, a vrednost je recnik s detaljima
        self.uredjaji = {} 

        # Recnik koji ce pamtiti dokle traje zabrana, da se vrati u automatski rezim, za svaki uredjaj
        # kljuc: uuid, vrednost: timestamp kada istice zabrana
        self.manual_override_tajmeri = {}

        # Radi sigurnog menjanja recnika iz niti -> sprecava se trka (kad vise niti istovremeno pristupa recniku)
        self.lock = threading.Lock()

        self.mqtt_client = mqtt.Client(client_id="CentralControler")
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_message = self.on_message       # Definisanje koja funkcija ce se pozvati kada stigne poruka

        # Pokusaj da otvoris fajl sa kriticnim vrednostima
        try:
            with open("json_files/critical_values.json", 'r') as f:
                self.critical_values = json.load(f)
        except FileNotFoundError:
            print("[GRESKA] Fajl critical_values.json nije pronadjen! Postavljaju se default vrednosti.")
            
            # Default vrednosti ukoliko fajl ne postoji
            self.critical_values = {
                "wind": 40,   
                "light":{
                    "max": 22000,
                    "min": 500
                },
                "rain": 85,
                "temperature": 30,
                "obstacle": 1
            }

        # Recnik za cuvanje poslednjih merenja -> odmah ga pravimo sa pocetnim vrednostima
        self.trenutna_merenja = {"wind": 0, "rain": 0, "temperature": 20, "light": 1000, "obstacle": 0}
        
        # vreme budjenja kako bi se podigle roletne
        self.vreme_budjenja = {
            "sat": 7,
            "minut": 0
        }

        # Pocetni sistemski rezim, cim se kontroler upali, je AUTOMATSKI
        self.sistemski_mod = "AUTOMATIC"
        self.prethodni_mod = "AUTOMATIC"

    # Provera za dan i vreme
    def day_check(self):

        # Postavljanje flag-a koji sprecava da kontroler salje komandu neprekidno tokom citavog minuta (od 07:00 do 07:01)
        komanda_poslata_danas = False
        poslednji_dan_izvrsenja = -1

        while True:
            sada = datetime.datetime.now()
            trenutni_dan = sada.weekday()

            # Resetujemo zastavicu ako je poceo novi dan
            if trenutni_dan != poslednji_dan_izvrsenja:
                komanda_poslata_danas = False

            # Da li je radni dan (0-4) i da li je tacno vreme za jutarnje dizanje? (Podesavamo na vreme koje nam treba za testiranje)
            if trenutni_dan <= 4 and sada.hour == self.vreme_budjenja['sat'] and sada.minute == self.vreme_budjenja['minut']:
                if not komanda_poslata_danas:

                    # proveri da li je sistem u SAFE_MODE
                    if self.sistemski_mod == "SAFE_MODE":
                        print("[BLOKIRANO] Vreme je za jutarnje podizanje roletni, medjutim sistem je u SAFE MODE. Akcija preskocena!")
                        time.sleep(5)       # spavanje niti na kratko, ukoliko oluja mozda prodje brzo
                        continue

                    opis = "Automatsko jutarnje pokretanje: Radni dan, 07:00h. Podizanje svih roletni u objektu."
                    self.notifikacije("info", "vremenski_tajmer", opis)
                    
                    # Slanje komande za otvaranje svih roletni (ARCH-3.4)
                    zahtev = {
                        "command_type": "SET",
                        "action": "OPEN",
                        "target_position": 0,
                        "vreme": time.time()
                    }

                    self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev))
                    
                    komanda_poslata_danas = True
                    poslednji_dan_izvrsenja = trenutni_dan

            time.sleep(5)

    def notifikacije(self, tip, izvor, opis, uredjaj_id=None):
        # Generise i salje struktuirano obavestenje u JSON formatu na MQTT temu
        # Tipovi:
        #       'info' -> normalni dogadjaji (npr. povezivanje uredjaja)
        #       'warning' -> potencijalni problemi (npr. baterija je ispod 20%)
        #       'critical' -> ozbiljni kvarovi (npr. prekid rada senzora ili prazna baterija)
        
        # Generisanje vremenske oznake u formatu DD:MM:YYYY HH:mm:ss
        vremenska_oznaka = datetime.datetime.now().strftime("%d:%m:%Y %H:%M:%S")
        
        # Pakovanje JSON strukture prema zahtevima ARCH-7.1
        poruka_json = {
            "tip": tip.lower(),
            "vremenska_oznaka": vremenska_oznaka,
            "izvor": izvor,
            "opis": opis,
            "uredjaj_id": uredjaj_id if uredjaj_id else "KONTROLER"
        }

        tema = f"home/notifications/{tip.lower()}"

        # Slanje na MQTT broker
        # qos (Quality of Service) = 1 -> garantuje da ce poruka sigurno stici do brokera, bar jednom
        self.mqtt_client.publish(tema, json.dumps(poruka_json), qos=1)
        
        print(f"[{tip.upper()} OBAVESTENJE] Poslato na {tema}: {opis}")
        
        if tip.lower() in ['warning', 'critical']:
            self.cuvanje_notifikacije(poruka_json)

    def cuvanje_notifikacije(self, poruka):
        # Pomocna metoda koja cuva warning i critical poruke u poseban fajl
        
        try:
            # Otvaramo fajl u 'append' modu
            # Nova poruka se doda na sam kraj, i tako se cuva kompletna istorija
            with open("json_files/dijagnostika_log.json", "a", encoding="utf-8") as f:
                f.write(json.dumps(poruka, ensure_ascii=False) + "\n")
        except Exception as e:
            print(f"[GRESKA] Neuspesno cuvanje dijagnostike: {e}")

    # Funkcija koja se aktivira kada se kontroler poveze na MQTT broker
    def on_connect(self, client, useradata, flags, rc):
        if rc == 0:
            print("Kontroler uspesno povezan na MQTT broker.")

            client.subscribe("home/sensors/+/value")
            client.subscribe("home/actuators/+/state")
            client.subscribe("home/sensors/device/response")
            client.subscribe("home/actuators/device/response")
            client.subscribe("home/sensors/property/response")
            client.subscribe("home/actuators/property/response")

            client.subscribe("home/status/#")

            # Kontroler slusa novu temu za aplikaciju
            client.subscribe("home/app/command")

            print("[INFO] Kontroler je uspesno pretplacen na sve teme.")
        else:
            print("Greska pri povezivanju na MQTT broker!")

    def start_mqtt(self):
        try:
            self.mqtt_client.connect("localhost", 1883, 60)
            self.mqtt_client.loop_start()

            print("MQTT povezivanje pokrenuto.")
        except Exception as e:
            print("Greska pri povezivanju na MQTT broker!")

    # Funkcija koja se automatski aktivira kada na neku od pretplacenih tema stigne poruka sa brokera
    def on_message(self, client, userdata, msg):

        topic = msg.topic

        # Parsiranje JSON-a
        try:
            # Dekodiranje bajtova u string, a zatim pretvaranje u Python recnik (JSON)
            payload = json.loads(msg.payload.decode('utf-8'))
        except Exception as e:
            print(f"[GRESKA] Neispravan JSON format: {e}")
            return
        
        # Provera da li je poruka stigla sa teme home/app/command
        if topic == "home/app/command":
            self.obradi_komandu(payload)
            return
        
        # Podela topic-a na delove kako bismo saznali ko salje poruku
        delovi_topica = topic.split('/')

        if "commands" in delovi_topica:
            tip_uredjaja = delovi_topica[2]     # 'shutter' ili 'awning'
            akcija = payload.get("action") or payload.get("command")
            pozicija = payload.get("target_position")
            
            opis_notifikacije = f"Primljena RUCNA komanda sa MQTT Explorer-a za {tip_uredjaja}: {akcija}"
            if pozicija is not None:
                opis_notifikacije += f" na poziciju {pozicija}%"
                
            self.notifikacije("info", "mqtt_explorer_ručno", opis_notifikacije)
            
            # Prosledjujemo komandu direktno na pravi aktuatorski topic
            if tip_uredjaja == "shutter":
                self.mqtt_client.publish("home/actuators/shutter/command", msg.payload)
            elif tip_uredjaja == "awning":
                self.mqtt_client.publish("home/actuators/awning/command", msg.payload)
            return

        # KORISNICKE KOMANDE:

        # Obrada odgovora sa zajednickih tema (duzina niza delova = 4)
        # Pogadja teme formatirane kao: home/sensors/device/response, home/actuators/property/response, itd.

        if len(delovi_topica) == 4 and delovi_topica[3] == "response":
            vrsta_uredjaja = delovi_topica[1]       # 'sensors' ili 'actuators'
            vrsta_odgovora = delovi_topica[2]       # 'device' ili 'property'

            # Posto nema UUID-ja u samom topic-u, uredjaj salje svoj ID unutar JSON-a
            uredjaj_uuid = payload.get("id") or payload.get("uuid")
            
            if not uredjaj_uuid:
                print("[KONTROLER] Primljen odgovor, ali nedostaje UUID u poruci!")
                return

            # Izvlacimo akciju iz payload-a (ako postoji, npr. SET_MODE, MOVE, STOP...)
            akcija = payload.get("action")

            # Logika za promenu rezima (SET_MODE) 
            if akcija == "SET_MODE":
                novi_mod = payload.get("mode")

                # Ako je sistem u SAFE MODE, korisnik ne sme rucno da menja modove, ni da pomera opremu
                if self.sistemski_mod == "SAFE_MODE":
                    print("[ZABRANJENO] Sistem je u SAFE MODE rezimu zbog nepogoda. Promena moda nemoguca!\n")
                    self.notifikacije("warning", "kontroler_logika", f"Odbijen pokusaj promene moda u {novi_mod}. Sistem je blokiran u SAFE_MODE!\n", uredjaj_uuid)
                    return

                self.sistemski_mod = novi_mod
                print(f"[REZIM SISTEMA] Rezim sistema uspesno promenjen na: {self.sistemski_mod}\n")
                self.notifikacije("info", "korisnicka_aplikacija", f"Sistemski rezim rada uspesno promenjen na: {self.sistemski_mod}\n")

                # Akcije pri rucnom ulasku u modove (saljemo direktno na zajednicki komandni topik)
                if self.sistemski_mod in ["AWAY", "NIGHT"]:
                    print(f"[{self.sistemski_mod}] Bezbednosno zatvaranje: roletne 100%, tende 0%.")
                    
                    zahtev1 = {
                        "command_type": "SET",
                        "action": "CLOSE",
                        "target_position": 100,
                        "vreme": time.time()
                    }
                    
                    zahtev2 = {
                        "command_type": "SET",
                        "action": "CLOSE",
                        "target_position": 0,
                        "vreme": time.time()
                    }

                    self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev1))
                    self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev2))
                    
                    return

            # Logika za rucno upravljanje (MOVE/STOP) i tajmeri
            elif akcija in ["MOVE", "STOP"]:
                if self.sistemski_mod in ["AUTOMATIC", "NIGHT"]:
                    with self.lock:
                        # Upisujemo vremensku tacku: trenutno vreme + 60 sekundi hladjenja
                        self.manual_override_tajmeri[uredjaj_uuid] = time.time() + 60

                    print(f"[RUCNO UPRAVLJANJE] Korisnik upravlja sa {uredjaj_uuid}. Automatika za ovaj uredjaj se ignorise narednih 60s.\n")
                    self.notifikacije("info", "korisnicka_aplikacija", f"Aktivirano rucno upravljanje (60 minuta) za uredjaj {uredjaj_uuid}. Automatika svetlosti/temperature ignorisana.\n", uredjaj_uuid)

            # Cuvanje statistike i stanja uredjaja (SSDP baza kontrolera) 
            with self.lock:
                if uredjaj_uuid in self.uredjaji:
                    if vrsta_odgovora == "device":

                        # Cuvanje kompletnog JSON-a
                        self.uredjaji[uredjaj_uuid]['dev_info'] = payload

                        print("\n" + "╔" + "═"*55 + "╗")
                        print(f"║ [KONTROLER] PRIMLJEN ODGOVOR: {payload.get('response_type', 'RespondDevInfo')} ║")
                        print("╠" + "═"*55 + "╣")
                        print(f" ── Naziv uredjaja:   {payload.get('name', 'Nepoznato')}")
                        print(f" ── UUID uredjaja:    {payload.get('uuid') or payload.get('id', 'Nema')}")
                        print(f" ── Status/Stanje:   {payload.get('status', 'Nema')}")
                        if "battery" in payload:
                            print(f" ── Nivo baterije:   {payload.get('battery')}%")
                        print("╚" + "═"*55 + "╝\n")

                    elif vrsta_odgovora == "property":

                        # Izvlacenje vrednosti u zavisnosti od toga sta je uredjaj poslao u JSON-u
                        #vrednost = payload.get("val") or payload.get("value") or payload.get("position_percent")
                        
                        vrednost = payload.get('val')
                        if vrednost is None:
                            vrednost = payload.get('value')
                        if vrednost is None:
                            vrednost = payload.get('position_percent')

                        # Upisivanje poslednjeg poznatog podatka u SSDP tabelu
                        self.uredjaji[uredjaj_uuid]['zadnji_podaci'] = vrednost

                        if 'dev_info' not in self.uredjaji[uredjaj_uuid]:
                            self.uredjaji[uredjaj_uuid]['dev_info'] = {}
                                            
                        self.uredjaji[uredjaj_uuid]['dev_info'].update(payload)

                        if vrsta_uredjaja == "sensors":
                            tip_senzora = uredjaj_uuid.split('-')[0]
                            self.trenutna_merenja[tip_senzora] = vrednost

                        print("\n" + "╔" + "─"*55 + "╗")
                        print(f"║ [KONTROLER] PRIMLJEN ODGOVOR: {payload.get('response_type', 'RespondPropertyInfo')} ║")
                        print("╠" + "─"*55 + "╣")
                        print(f" ── Naziv uredjaja:   {payload.get('name', 'Nepoznato')}")
                        print(f" ── UUID uredjaja:    {payload.get('uuid') or payload.get('id', 'Nema')}")
                        
                        # Ako je senzor, ispisi njegovu izmerenu vrednost
                        if "value" in payload:
                            izmereno = payload.get('value', 0.0)

                            print(f" ── Izmerena vrednost: {round(izmereno,1)}")
                        
                        # Ako je aktuator, ispisi status, poziciju i poslednju akciju
                        if "status" in payload:
                            print(f" ── Trenutni status:  {payload.get('status')}")

                        if "position_percent" in payload:
                            izmereno = payload.get('position_percent', 0.0)
                            print(f" ── Pozicija (%):     {round(izmereno)}%")
                            self.mqtt_client.publish("pozicija", izmereno)


                        if "last_action" in payload:
                            print(f" ── Poslednja akcija: {payload.get('last_action')}")

                        elif "last action" in payload:      # Fallback za zastitu od slucajnih razmaka u stringu kljuca
                            print(f" ── Poslednja akcija: {payload.get('last action')}")

                        elif "action" in payload:
                            print(f" ── Pokrenuta akcija: {payload.get('action')}")

                        print("╚" + "─"*55 + "╝\n")
                    
                    self.uredjaji[uredjaj_uuid]['vreme_prijema'] = time.time()
                    self.uredjaji[uredjaj_uuid]['status'] = "aktivan"
                    
                #else:
                    #print(f"[MQTT ODGOVOR] Stigao odgovor za neregistrovan uredjaj: {uredjaj_uuid}")
            return
        
        elif len(delovi_topica) >= 2 and delovi_topica[1] == "status":   # aktuator salje stanje nakon sto je zavrsio akciju/izvrsio komadnu

            tip_aktuatora = delovi_topica[2]  # 'shutter' ili 'awning'
            uuid_uredjaja = delovi_topica[3]  # ID uređaja

            akcija = payload.get("action")
            pozicija = payload.get("position_percent")
            ime_uredjaja = payload.get("name")


            # Kontroler pamti poziciju roletne/tende
            with self.lock:
                if uuid_uredjaja in self.uredjaji:
                    self.uredjaji[uuid_uredjaja]['zadnji_podaci'] = pozicija

            # ispisi u kontroleru ishod akcije
            print("****************************************************************************")
            print(f"STIGLA POTVRDA: {ime_uredjaja} [{uuid_uredjaja}] -> {akcija} ({pozicija}%)")
            print("****************************************************************************")

            #Salje se ista poruka aplikaciji
            if akcija in ["CLOSE_FINISHED", "OPEN_FINISHED", "STOPPED"]:
                poruka_za_app = {
                    "tip": "NOTIFIKACIJA",
                    "tekst": f"STIGLA POTVRDA: {ime_uredjaja} [{uuid_uredjaja}] -> {akcija} ({pozicija}%)"
                }
                self.mqtt_client.publish("home/app/obavestenja", json.dumps(poruka_za_app))    

            if payload.get('status') == "ERROR":   # Ukoliko je stigao error - motor je stao
                self.uredjaji[uuid_uredjaja]['status'] = "pokvaren"  # Promeni status tog aktuatora
            else:
                # Ispisi u kontroleru ishod akcije
                print("--------------------------------------------------------------------------------")
                print(f"AKTUATOR JAVLJA STANJE: {ime_uredjaja} [{uuid_uredjaja}] -> {akcija} ({pozicija}%)\n")

        # PODACI SA SENZORA ILI AKTUATORA:

        # ako je putanja home/sensors/+/value
        # delovi_topica[2] - tip senzora
        # delovi_topica[3] - value 
        elif len(delovi_topica) == 4 and (delovi_topica[3] == "value"):

            # Izvlacenje jedinstvenog ID-ja posiljaoca iz JSON poruke
            sensor_uuid = payload.get('id')

            # Ukoliko nema ID-ja, ignorisemo
            if not sensor_uuid:
                return
            
            vrednost = payload.get('val') if payload.get('val') is not None else payload.get('position')

            # Kontroler pamti vrednost senzora
            with self.lock:
                if sensor_uuid in self.uredjaji:
                    self.uredjaji[sensor_uuid]['zadnji_podaci'] = vrednost

            tip_poruke = "Aktuator" if "actuator" in sensor_uuid.lower() else "Senzor"
            print(f"[MQTT PODATAK] {tip_poruke} {sensor_uuid} javlja vrednost: {vrednost}")

            # Osvezavanje SSDP tabele aktivnih uredjaja
            with self.lock:
                if sensor_uuid in self.uredjaji:
                    self.uredjaji[sensor_uuid]['zadnji_podaci'] = vrednost
                    self.uredjaji[sensor_uuid]['vreme_prijema'] = time.time()
                    self.uredjaji[sensor_uuid]['status'] = "aktivan"
                #else:
                    #print(f"[SSDP PROVERA] Primljen podatak za neregistrovan uredjaj: {sensor_uuid}")

            # Uzimamo podatak koji je tip senzora iz njegovog naziva
            tip_senzora = sensor_uuid.split('-')[0]
            
            # Osvezavamo nas recnik trenutnih merenja kako bismo imali celokupno stanje kuce
            self.trenutna_merenja[tip_senzora] = vrednost

            # SAFE MODE:

            # Detekcija prepreke na IC senzoru
            if tip_senzora == "obstacle" and vrednost == 1:
                print("[HITNO - SAFE MODE] Detektovana prepreka! Momentalni STOP za roletne!")
                self.sistemski_mod = "SAFE_MODE"
                self.mqtt_client.publish("safeMode", "SAFE MODE ACTIVE")

                self.notifikacije("critical", "ic_senzor", f"Kriticno stanje! Detektovana fizicka prepreka na uredjaju {sensor_uuid}. Pokrenuto hitno zaustavljanje!", sensor_uuid)

                zahtev = {
                    "command_type": "SET",
                    "action": "STOP",
                    "target_position": 0,
                    "vreme": time.time()
                }

                self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev))
                return

            # Detekcija kriticnog vetra 
            elif self.trenutna_merenja["wind"] > self.critical_values["wind"]:

                # Provera da vec nismo aktivirali SAFE_MODE kako ne bismo slali duple komande
                if self.sistemski_mod != "SAFE_MODE":
                    self.prethodni_mod = self.sistemski_mod     # Pamtimo mode pre oluje kako bismo se kasnije vratili u njega
                    self.sistemski_mod = "SAFE_MODE"
                    self.mqtt_client.publish("safeMode", "SAFE MODE ACTIVE")
                    print(f"[ALARM - SAFE MODE] Vetar ({self.trenutna_merenja['wind']} km/h) prejak! Uvlacenje hardvera.")
                    self.notifikacije("critical", "senzor_vetra", f"Kriticni vremenski uslovi! Vetar iznosi {self.trenutna_merenja['wind']} km/h. Aktiviran SAFE MODE: Tende uvucene, roletne spustene.", sensor_uuid)
           
                    zahtev1 = {
                        "command_type": "SET",
                        "action": "CLOSE",
                        "target_position": 100,
                        "vreme": time.time()
                    }

                    zahtev2 = {
                        "command_type": "SET",
                        "action": "CLOSE",
                        "target_position": 0,
                        "vreme": time.time()
                    }
                    
                    self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev2))
                    self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev1))
                
                return

            # Vracanje iz SAFE MODE, kada opasnost prodje, u prethodni mode
            if self.sistemski_mod == "SAFE_MODE":
                if self.trenutna_merenja["wind"] < self.critical_values["wind"] and self.trenutna_merenja["obstacle"] == 0:
                    self.sistemski_mod = self.prethodni_mod
                    print(f"[ALARM PRESTAO] Uslovi su ponovo bezbedni. Povratak u rezim: {self.sistemski_mod}\n")
                    self.notifikacije("info", "kontroler_logika", f"Vremenske nepogode i prepreke su prosle. Sistem se vraca u rezim: {self.sistemski_mod}\n")
                return

            # AUTOMATIC MODE:

            if self.sistemski_mod == "AUTOMATIC":
                
                # Provera da li je bilo koji uredjaj tog tipa pod manuelnoj blokadom
                def je_pod_overrideom(tip_uredjaja):        # tip_uredjaja moze biti "shutter" ili "awning"
                    trenutno_vreme = time.time()
                    
                    # Prolazimo kroz sve aktivne manual override tajmere u recniku
                    # list(...) se koristi kako bismo bezbedno mogli da brisemo kljuceve iz recnika tokom same petlje
                    for uredjaj_id, vreme_isteka in list(self.manual_override_tajmeri.items()):
                        
                        # Provera da li se u ID-ju nalazi tip 
                        if tip_uredjaja in uredjaj_id:
                            if trenutno_vreme < vreme_isteka:
                                # Nadjen je uredjaj tog tipa koji je pod override-om
                                return True
                            else:
                                # Tajmer je istekao, brisemo ga iz recnika
                                del self.manual_override_tajmeri[uredjaj_id]
                                print(f"[AUTOMATIKA] Istekao tajmer za {uredjaj_id}. Uredjaj je vracen na automatsko upravljenje.\n")
                                self.notifikacije("info", "kontroler_logika", f"Isteklo rucno upravljanje za {uredjaj_id}. Vraceno na automatsko upravljanje.\n", uredjaj_id)
                                
                    return False
                
                # Donosenje odluka na osnovu tipa senzora koji je poslao podatak
                match tip_senzora:
                    case "wind":
                        if not je_pod_overrideom("awning"):
                            if 20 <= vrednost <= 29:
                                print(f"[AUTOMATIKA VETAR] Vetar {vrednost} km/h. Sve tende na 25%.")
                                self.notifikacije("info", "automatika_vetar", f"Srednji vetar ({vrednost} km/h). Automatsko povlacenje tendi na 25% otvorenosti (75% uvuceno).", sensor_uuid)
                                
                                zahtev = {
                                    "command_type": "SET",
                                    "action": "MOVE",
                                    "target_position": 25,
                                    "vreme": time.time()
                                }
                                
                                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev))

                            elif 6 <= vrednost <= 19:
                                print(f"[AUTOMATIKA VETAR] Vetar {vrednost} km/h. Sve tende na 50%.")
                                self.notifikacije("info", "automatika_vetar", f"Slab vetar ({vrednost} km/h). Automatsko povlacenje tendi na 50% otvorenosti.", sensor_uuid)

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "MOVE",
                                    "target_position": 50,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev))
                    
                    case "rain":
                        if vrednost > self.critical_values['rain']:
                            print(f"[AUTOMATIKA KISA] Kisa ({vrednost}%). Zatvaranje hardvera na 100%.")                            
                            self.notifikacije("info", "automatika_kisa", f"Detektovane padavine iznad praga ({vrednost}). Pokretanje zastitnog zatvaranja.", sensor_uuid)
                            
                            if not je_pod_overrideom("awning"):

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 0,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev))
                            
                            if not je_pod_overrideom("shutter"):

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 100,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev))
                    
                    case "light":
                        # Proveravamo da li je neka roletna ili neka tenda pod rucnom kontrolom
                        roletne_blokirane = je_pod_overrideom("shutter")
                        tende_blokirane = je_pod_overrideom("awning")

                        # Automatski prelazak u NIGHT mod ukoliko padne mrak (vrednost van dozvoljenog opsega)
                        if vrednost < self.critical_values['light']['min'] or vrednost > self.critical_values['light']['max']:
                            self.sistemski_mod = "NIGHT"
                            print("[AUTOMATIKA] Pao mrak. Prelazak sistema u NIGHT mod.")
                            self.notifikacije("info", "automatika_svetlost", f"Nivo osvetljenja izvan opsega ({vrednost} lux). Sistem prelazi u NIGHT MODE.", sensor_uuid)

                            # Saljemo komandu tendama SAMO ako nijedna tenda nije pod rucnim override-om
                            if not tende_blokirane:
                                print("[AUTOMATIKA] Zatvaranje svih tendi na 0% zbog mraka.")

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 0,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev))
                            else:
                                print("[IGNORISANJE] Komanda za tende se preskace, jer korisnik rucno upravlja nekom tendom.")
                                
                            # Saljemo komandu roletnama samo ako nijedna roletna nije pod rucnim override-om
                            if not roletne_blokirane:
                                print("[AUTOMATIKA] Spustanje svih roletni na 100% zbog mraka.")

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 100,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev))
                            else:
                                print("[IGNORISANJE] Komanda za roletne se preskace, jer korisnik rucno upravlja nekom roletnom.")

                    case "temperature":
                        if vrednost > self.critical_values['temperature']:
                            print(f"[LOGIKA] Visoka temperatura ({vrednost}°C). Pravi se hlad: tende 100%, roletne 50%.")
                            self.notifikacije("info", "automatika_temperatura", f"Visoka ambijentalna temperatura ({vrednost}°C). Pokretanje optimizacije hlada.", sensor_uuid)

                            if not je_pod_overrideom("awning"):

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 0,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev))
                            
                            if not je_pod_overrideom("shutter"):

                                zahtev = {
                                    "command_type": "SET",
                                    "action": "CLOSE",
                                    "target_position": 0,
                                    "vreme": time.time()
                                }

                                self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev))
            
            # Izlazak iz NIGHT MODE - ujutru kad svane
            elif self.sistemski_mod == "NIGHT" and tip_senzora == "light":
                if self.critical_values['light']['min'] <= vrednost <= self.critical_values['light']['max']:                    
                    self.sistemski_mod = "AUTOMATIC"
                    print("[AUTOMATSKI REZIM NAKON SVITANJA] Sunce je izaslo. Sistem se vraca u AUTOMATSKI REZIM.")
                    self.notifikacije("info", "automatika_svetlost", f"Detektovano svitanje ({vrednost} lux). Sistem se uspesno vraca u automatski rezim.", sensor_uuid)

    # Pretvaranje HTTP/UDP poruke u Python recnik radi lakseg pristupa zaglavljima
    def parse_headers(self, message):
        headers = {}
        lines = message.split('\r\n')
        for line in lines[1:]:
            if ":" in line:
                key, val = line.split(":", 1)
                headers[key.strip().upper()] = val.strip()
        return headers
    
    # Izvlaci se max age vrednost iz CACHE-CONTROL
    # Senzor sam kaze kontroleru koliko dugo sme da ga ceka dok ne predje u offline
    def extract_timeout(self, headers):
        # Izvlacenje sekundi iz CACHE-CONTROL
        cache = headers.get('CACHE-CONTROL', "")
        if "max-age=" in cache:
            try:
                # Izolujemo broj sekundi iz formata
                return int(cache.split('=')[1])
            except (IndexError, ValueError):
                return 10           # Default u slucaju greske u formatu
        return 10                   # Default ukoliko senzor ne posalje CACHE-CONTROL

    def listener(self):
        # Sve vreme slusa Multicast na mrezi
        # Hvata NOTIFY poruke koje uredjaji sami salju kada se ukljuce (alive) ili iskljuce (byebye)

        mcast_addr = '239.255.255.250'
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', 1900))

        # Omogucava kontroleru da cuje sve uredjaje na mrezi istovremeno
        mreq = struct.pack("4sl", socket.inet_aton(mcast_addr), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)

        print("--- KONTROLER: Slusam mrezu ---")
        while True:
            # Ceka poruku sa mreze i uzima adresu posiljaoca
            data, addr = sock.recvfrom(2048)

            # Bajtovi se pretvaraju u tekst -> ignorisu se greske u karakterima
            msg = data.decode('utf-8', errors='ignore')
            
            headers = self.parse_headers(msg)
            
            uuid = headers.get('USN')
            if not uuid: continue

            # Provera da li je senzor ili aktuator
            tip_uredjaja = headers.get('NT') or headers.get('ST')
            kategorija = None                   # Default vrednost, nema dodeljenu kategoriju

            if tip_uredjaja:
                if "sensors" in tip_uredjaja.lower():
                    kategorija = "Senzor"
                elif "actuators" in tip_uredjaja.lower():
                    kategorija = "Aktuator"

            # Ignorisemo nepoznate uredjaje -> ne dozvoljavamo ulaz
            if kategorija is None:
                continue
            
            # Tek nakon uspesne identifikacije, izvlacimo timeout i ostale podatke
            senzor_timeout = self.extract_timeout(headers)

            with self.lock:
                if "NOTIFY" in msg:
                    # Obrada byebye poruke. Uredjaj javlja da se normalno gasi
                    if headers.get('NTS') == "ssdp:byebye":
                        if uuid in self.uredjaji:
                            self.uredjaji[uuid]['status'] = "neaktivan"
                            print(f"\n[ODLAZAK] Uredjaj {uuid} se iskljucio.")
                    else:
                        # Obrada alive poruke ili osvezavanje statusa postojeceg uredjaja
                        if uuid in self.uredjaji:
                            # Ako uredjaj vec postoji, azuriramo samo mrezne parametre, 'zadnji_podaci' se ne diraju
                            self.uredjaji[uuid]["vreme_prijema"] = time.time()
                            self.uredjaji[uuid]["status"] = "aktivan"
                            self.uredjaji[uuid]["ip"] = addr[0]
                            self.uredjaji[uuid]["timeout"] = senzor_timeout
                        else:
                            # Ako je uredjaj potpuno nov, tek tada pravimo recnik i stavljamo pocetnu vrednost
                            print(f"\n[AKTIVAN] Novi uredjaj: {headers.get('FRIENDLY-NAME')} ({uuid})")
                            self.uredjaji[uuid] = {
                                "ip": addr[0], 
                                "tip": tip_uredjaja,
                                "kategorija": kategorija,
                                "ime": headers.get('FRIENDLY-NAME'),
                                "vreme_prijema": time.time(),
                                "status": "aktivan",
                                "timeout": senzor_timeout,
                                "zadnji_podaci": "Cekaju se podaci..."  # Postavlja se samo jednom
                            }
                else:
                    # Obrada direktnih RESPONSE poruka na M-SEARCH pretragu
                    if uuid in self.uredjaji:
                        # Isti princip i za M-SEARCH odgovor: osvezi mrezne podatke, ne dira se ono sto je upisao MQTT
                        self.uredjaji[uuid]["vreme_prijema"] = time.time()
                        self.uredjaji[uuid]["status"] = "aktivan"
                        self.uredjaji[uuid]["ip"] = addr[0]
                        self.uredjaji[uuid]["timeout"] = senzor_timeout
                    else:
                        self.uredjaji[uuid] = {
                            "ip": addr[0], 
                            "tip": tip_uredjaja, 
                            "kategorija": kategorija,
                            "ime": headers.get('FRIENDLY-NAME'),
                            "vreme_prijema": time.time(),
                            "status": "aktivan",
                            "timeout": senzor_timeout,
                            "zadnji_podaci": "Cekaju se podaci..."
                        }
                    
                    print(f"\n[ODGOVOR] Nadjen uredjaj: {headers.get('FRIENDLY-NAME')}")

    # Nadzorna nit koja proverava vreme prijema, periodicno
    # Ako je proslo vise vremena od dozvoljenog timeout-a, uredjaj postaje neaktivan
    def network_monitor(self):
        while True:
            time.sleep(2)           # Provera na svake 2 sekunde
            trenutno = time.time()

            with self.lock:
                # Provera timeout-a uredjaja (koristimo list() zbog bezbednosti niti)
                for uuid, info in list(self.uredjaji.items()):
                    
                    # Svaki uredjaj ima svoju granicu, ukoliko nema, stavljamo default 10
                    individualna_granica = info.get('timeout', 10)

                    if trenutno - info.get('vreme_prijema', 0) > individualna_granica:
                        
                        if info.get('status') == "aktivan":
                            info['status'] = "neaktivan"
                            print(f"\n[VREMENSKI PREKID] Uredjaj {uuid} je prestao da salje podatke.")
                            
                            # Vracena funkcionalnost -> generisanje WARNING obavestenja
                            opis_kvara = f"Gubitak komunikacije sa uredjajem: {info.get('ime', 'Nepoznato')} ({uuid}). Uredjaj je neaktivan!"
                            self.notifikacije("warning", "mrezni_monitor", opis_kvara, uredjaj_id=uuid)

                # Ciscenje isteklih Manual Override tajmera
                # Sada je unutar lock-a. Sprecava trku za resurse
                for uredjaj_id, vreme_isteka in list(self.manual_override_tajmeri.items()):
                    
                    # Provera da li je trenutno sistemsko vreme (time.time()) proslo zadato vreme isteka
                    if trenutno >= vreme_isteka:
                        # Brisemo uredjaj iz recnika i automatika ponovo ima kontrolu nad ovim uredjajem
                        del self.manual_override_tajmeri[uredjaj_id]
                        print(f"\n[TAJMER] Isteklo upravljanje za {uredjaj_id}. Uredjaj vracen na automatsko upravljanje.")
                        
    # Pretrage za uredjajima slanjem M-SEARCH poruke na multicast adresu
    def send_m_search(self):
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            "MAN: \"ssdp:discover\"\r\n"
            "ST: ssdp:all\r\n"
            "MX: 3\r\n\r\n"
        ).encode()

        # Pravimo poseban soket samo za ovu pretragu
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.settimeout(2.0)           # Ceka odgovor 2 sekunde pre zatvaranja soketa
        
        try:
            s.sendto(msg, ('239.255.255.250', 1900))
            print("\n[KONTROLER] Poslat M-SEARCH, cekam direktne odgovore...")

            # Dok ne istekne tajmer, slusa direktne odgovore -> Unicast
            while True:
                data, addr = s.recvfrom(2048)
                msg_resp = data.decode('utf-8', errors='ignore')

                if "HTTP/1.1 200 OK" in msg_resp:
                    headers = self.parse_headers(msg_resp)
                    uuid = headers.get('USN')
                    if uuid:

                        tip_odgovora = headers.get('ST')    # Kod M-SEARCH odgovor je uvek ST
                                                            # Ali posto imamo sensors/actuators, 
                                                            # moramo definisati dodatnu promenljivu specificno za ovaj odgovor
                        kategorija = None

                        if tip_odgovora:
                            if "sensors" in tip_odgovora.lower():
                                kategorija = "Senzor"
                            elif "actuators" in tip_odgovora.lower():
                                kategorija = "Aktuator"
                        
                        if kategorija is None:
                            continue

                        senzor_timeout = self.extract_timeout(headers)

                        with self.lock:
                            self.uredjaji[uuid] = {
                                "ip": addr[0],
                                "tip": tip_odgovora, 
                                "kategorija": kategorija,
                                "ime": headers.get('FRIENDLY-NAME', 'Nepoznato'),
                                "status": "aktivan",
                                "vreme_prijema": time.time(),
                                "timeout": senzor_timeout
                            }
                            print(f"[PRETRAGA] Nadjen uredjaj preko pretrage: {headers.get('FRIENDLY-NAME')}")
        except socket.timeout:
            print("[KONTROLER] Kraj skeniranja (timeout).")
        finally:
            s.close()

    def prikazi_listu(self):
        print("\n--- STATUSNA LISTA UREDJAJA ---")
        if not self.uredjaji:
            print("Nema registrovanih uredjaja.")
            return
        
        for uuid, info in self.uredjaji.items():
            # Uzimamo status, a ako ga nema, podrazumevamo da je neaktivan
            stanje = info.get('status', 'neaktivan')
            kategorija = info.get('kategorija', 'Nepoznato')
            marker = "[ONLINE]" if stanje == "aktivan" else "[OFFLINE]"

            print(f"{marker} ({kategorija}) Ime: {info['ime']} | ID: {uuid} | IP: {info['ip']}")

            if info.get('dev_info'):
                print(f"    ── Hardver Info: {info['dev_info']}")

            if info.get('zadnji_podaci'):
                print(f"    ── MQTT Podaci: {info['zadnji_podaci']}")
            else:
                print(f"    ── MQTT Podaci: (Cekam podatke...)")

    """
    def prikaz_stanja(self):
        print("\n[KONTROLER] Saljem zahteve za informacije i vrednosti uredjaja...")
        
        # Slanje zahteva za informacije o samom uredjaju (GetDevInfo)
        req_info = {"request_type": "GetDevInfo"}
        req_prop = {"request_type": "GetPropertyValue"}

        # Slanje na zajednicke teme za sve senzore
        self.mqtt_client.publish("home/sensors/device/request", json.dumps(req_info))
        self.mqtt_client.publish("home/sensors/property/request", json.dumps(req_prop))

        # Slanje na zajednicke teme za sve aktuatore
        self.mqtt_client.publish("home/actuators/device/request", json.dumps(req_info))
        self.mqtt_client.publish("home/actuators/property/request", json.dumps(req_prop))

        print("[KONTROLER] Zahtevi uspesno emitovani svim uredjajima odjednom.")
    """

    # Funkcije koje sluze za komunikaciju sa aplikacijom (novim terminalom)
    def obradi_komandu(self, payload):
        cmd = payload.get("app_command")

        if cmd == "SCAN":
            self.send_m_search()
            self.send_list_to_app()
        
        elif cmd == "GET_STATE":
            #self.prikaz_stanja()
            print("\n[KONTROLER] Primljen zahtev od aplikacije. Bude se uradjaji na mrezi...")

            req_info = {"request_type": "GetDevInfo"}
            req_prop = {"request_type": "GetPropertyValue"}

            # Slanje na zajednicke teme za sve senzore
            self.mqtt_client.publish("home/sensors/device/request", json.dumps(req_info))
            self.mqtt_client.publish("home/sensors/property/request", json.dumps(req_prop))

            # Slanje na zajednicke teme za sve aktuatore
            self.mqtt_client.publish("home/actuators/device/request", json.dumps(req_info))
            self.mqtt_client.publish("home/actuators/property/request", json.dumps(req_prop))

            time.sleep(3)

            # Funkcija koja sklapa sve osvezene podatke u jedan tekstualni izvestaj
            detalji_sistema = self.izvestaj()

            # Nova tema
            self.mqtt_client.publish("home/app/system_details", json.dumps({"tekst": detalji_sistema}))
            print("\n[KONTROLER] Detaljan izvestaj poslat aplikaciji.")

        elif cmd == "GET_DEVICES":
            self.send_list_to_app()

        elif cmd == "SET_WAKE_TIME":
            self.vreme_budjenja["sat"] = payload.get("sat")
            self.vreme_budjenja["minut"] = payload.get("minut")
            print(f"[USPESNO] Novo vreme budjenja postavljeno na: {self.vreme_budjenja['sat']}:{self.vreme_budjenja['minut']}h")

        elif cmd == "SET_MODE":
            novi_mod = payload.get("mode")
            
            if self.sistemski_mod == "SAFE_MODE":
                print("[ODBIJENO] Sistem je u SAFE MODE rezimu! Promena moda blokirana.")
                return
            
            self.sistemski_mod = novi_mod
            print(f"[USPESNO] Sistem mod promenjen na: {self.sistemski_mod}.")

            if novi_mod in ["AWAY", "NIGHT"]:

                zahtev1 = {
                    "command_type": "SET",
                    "action": "CLOSE", 
                    "target_position": 100,
                    "vreme": time.time()
                }

                zahtev2 = {
                    "command_type": "SET",
                    "action": "CLOSE", 
                    "target_position": 0,
                    "vreme": time.time()
                }

                self.mqtt_client.publish("home/actuators/shutter/command", json.dumps(zahtev1))
                self.mqtt_client.publish("home/actuators/awning/command", json.dumps(zahtev2))

        elif cmd == "HARDWARE_CONTROL":
            if self.sistemski_mod == "SAFE_MODE":
                print("[ODBIJENO] Sistem je u SAFE MODE rezimu! Upravljanje blokirano.")
                return
            
            tc_uredjaj = payload.get("uuid")
            akcija = payload.get("action")
            pozicija = payload.get("position")

            if "shutter" in tc_uredjaj.lower():
                tema_komande = f"home/actuators/shutter/{tc_uredjaj}/command"
            elif "awning" in tc_uredjaj.lower():
                tema_komande = f"home/actuators/awning/{tc_uredjaj}/command"
            else:
                return
            
            zahtev = {
                "command_type": "SET",
                "action": akcija, 
                "target_position": pozicija,
                "vreme": time.time()
            }

            self.mqtt_client.publish(tema_komande, json.dumps(zahtev))

            with self.lock:
                self.manual_override_tajmeri[tc_uredjaj] = time.time() + 3600

            opis_not = f"Korisnik je zadao komandu iz aplikacije za {tc_uredjaj}: {akcija}"
            
            if pozicija is not None:
                opis_not += f" na {pozicija}%"
            
            self.notifikacije("info", "terminal_kontrolera", opis_not, uredjaj_id=tc_uredjaj)

    def send_list_to_app(self):
        lista = {}

        with self.lock:
            for uuid, info in self.uredjaji.items():
                lista[uuid] = {
                    "ime": info["ime"],
                    "status": info["status"],
                    "kategorija": info["kategorija"],
                    "zadnji_podaci": info.get("zadnji_podaci", "Nema podataka")
                }

        self.mqtt_client.publish("home/app/device_list", json.dumps(lista))

    def izvestaj(self):
        izvestaj = "╔" + "═"*55 + "╗\n"
        izvestaj += f"║          DETALJAN PREGLED SISTEMA                     ║\n"
        izvestaj += "╠" + "═"*55 + "╣\n"
        izvestaj += f" ── Trenutni rezim sistema: {self.sistemski_mod}\n"
        izvestaj += f" ── Vreme budjenja:         {str(self.vreme_budjenja['sat']).zfill(2)}:{str(self.vreme_budjenja['minut']).zfill(2)}h\n"

        status_safe = "AKTIVAN (OPASNOST!)" if self.sistemski_mod == "SAFE_MODE" else "NEAKTIVAN (Sve je bezbedno)"
        izvestaj += f" ── Safe mode status:       {status_safe}\n"
        izvestaj += "╚" + "═"*55 + "╝\n\n"

        with self.lock:
            if not self.uredjaji:
                izvestaj += " Nema registrovanih uredjaja na mrezi.\n"
            else:
                for uuid, info in self.uredjaji.items():
                    
                    # RespondDevInfo
                    izvestaj += "╔" + "═"*55 + "╗\n"
                    izvestaj += f"║ [APLIKACIJA] PREGLED UREDJAJA: RespondDevInfo         ║\n"
                    izvestaj += "╠" + "═"*55 + "╣\n"
                    izvestaj += f" ── Naziv uredjaja:   {info.get('ime', 'Nepoznato')}\n"
                    izvestaj += f" ── UUID uredjaja:    {uuid}\n"

                    stanje = info.get('status', 'neaktivan')
                    izvestaj += f" ── Status/Stanje:    {stanje}\n"

                    # Ako imamo sacuvane dev_info detalje, prikazi ih
                    dev_info = info.get('dev_info', {})
                    if "battery" in dev_info:
                        izvestaj += f" ── Nivo baterije:   {dev_info.get('battery')}%\n"
                    izvestaj += "╚" + "═"*55 + "╝\n\n"

                    # RespondPropertyInfo
                    izvestaj += "╔" + "─"*55 + "╗\n"
                    izvestaj += f"║ [APLIKACIJA] STATUS: RespondPropertyInfo              ║\n"
                    izvestaj += "╠" + "─"*55 + "╣\n"
                    izvestaj += f" ── Naziv uredjaja:   {info.get('ime', 'Nepoznato')}\n"
                    izvestaj += f" ── UUID uredjaja:    {uuid}\n"
                    izvestaj += f" ── Trenutni status:  {stanje}\n"

                    zadnji_podatak = info.get('zadnji_podaci', 'Nema podataka')

                    if info.get('kategorija') == "Aktuator":
                        # Ako je podatak broj (pozicija)
                        if isinstance(zadnji_podatak, (int, float)):
                            izvestaj += f" ── Pozicija (%):     {round(zadnji_podatak)}%\n"
                        else:
                            izvestaj += f" ── Pozicija (%):     {zadnji_podatak}\n"

                        zadnja_akcija = dev_info.get('last_action') or dev_info.get('action') or "STOPPED"
                        izvestaj += f" ── Poslednja akcija: {zadnja_akcija}\n"
                                
                    elif info.get('kategorija') == "Senzor":
                        if isinstance(zadnji_podatak, (int, float)):
                            izvestaj += f" ── Izmerena vrednost: {round(zadnji_podatak, 1)}\n"
                        else:
                            izvestaj += f" ── Izmerena vrednost: {zadnji_podatak}\n"

                    izvestaj += "╚" + "─"*55 + "╝\n"
            
        return izvestaj

if __name__ == "__main__":
    # Inicijalizacija objekta centralnog kontrolera pametne kuce
    ctrl = CentralController()

    # Nit za slusanje
    # daemon = True -> nit se gasi kada se ugasi glavni program
    threading.Thread(target=ctrl.listener, daemon=True).start()

    # Nit za monitoring
    threading.Thread(target=ctrl.network_monitor, daemon=True).start()

    # Nit za proveru dana i vremena
    threading.Thread(target=ctrl.day_check, daemon=True).start()

    # Povezivanje na MQTT broker
    ctrl.start_mqtt()
    
    print("[START] Kontroler radi u pozadini i ispisuje logove...")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("[GASENJE] Kontroler se gasi...")
        ctrl.mqtt_client.loop_stop()
        ctrl.mqtt_client.disconnect()