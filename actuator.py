import socket
import threading
import time
import struct
import paho.mqtt.client as mqtt
import json
import random

class SSDPAktuator:
    def __init__(self, config_data):
        self.running = True
        self.ssdp_aktivan = True 

        # Prima recnik (procitan JSON fajl), i na osnovu njega konfigurise parametre jedinstvene za ovaj aktuator
        
        self.uuid = config_data['uuid']     # Jedinstveni identifikator
        self.type = config_data['type']     # Tip uredjaja
        self.name = config_data['name']     # Ime uredjaja koje kontroler ispisuje u korisnickom interfejsu

        self.port = config_data['network']['port']
        self.interval = config_data['network']['ssdp_interval']     # Interval koji predstavlja na koliko sekundi se salju poruke da je ziv
        self.timeout = config_data['network']['ssdp_timeout']       # Zivotni vek poruke koji se prosledjuje kontroleru

        # Stanje aktuatora
        self.position_percent = 0          # Pocetna pozicija
        self.last_action = "STOPPED"       # Trenutna akcija/kretanje: STOPPED, OPENING, CLOSING
        
        # Cuvanje stanja iz JSON-a
        state_data = config_data.get('state', {})
        self.position_percent = state_data.get('position_percent', 0)
        self.state = state_data.get('status', "online")

        # Uzimamo puno vreme kretanja (0-100%) iz JSON-a
        # Ako ne postoji, stavljamo default 12 sekundi
        self.full_travel_time = config_data.get('specification', {}).get('full_travel_time_seconds', 12)
        
        # Lock za bezbedno menjanje pozicije izmedju niti
        self.state_lock = threading.Lock()

        # SSDP (Simple Service Discovery Protocol) specifikacije
        # '239.255.255.250' je standardna IP adresa za UPnP/SSDP lokalni multicast na portu 1900
        self.mcast_group = ('239.255.255.250', 1900)
        
        # Preuzimanje lokalne IP adrese racunara na mreznom interfejsu (npr. 192.168.1.X ili virtuelne masine)
        self.local_ip = socket.gethostbyname(socket.gethostname())
        
        # Drzi beskonacne petlje aktivnim dok se ne desi KeyboardInterrupt
        self.running = True

        self.mqtt_topic = config_data['mqtt']['topic']      # Tema na kojoj aktuator ceka komande od kontrolera

        # Na osnovu ovog split-a ce znati koji je aktuator -> shutter/awning
        if "/" in self.type:
            self.tip_uredjaja = self.type.split('/')[-1]    # Dobijamo 'awning' ili 'shutter'
        elif ":" in self.type:
            self.tip_uredjaja = self.type.split(':')[-1]
        else:
            self.tip_uredjaja = self.type
        
        self.topic_device_request = f"home/actuators/device/request"                            # Informacije o uredjaju
        self.topic_property_request = f"home/actuators/property/request"                        # Informacije o trenutnoj poziciji
        self.licni_komandni_topic = f"home/actuators/{self.tip_uredjaja}/{self.uuid}/command"
        
        self.mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id=self.uuid)
        
        self.mqtt_client.on_message = self.on_message
        self.mqtt_client.on_connect = self.on_connect

    def _create_message(self, method, nts=None):
        # Pomocna funkcija koja sklapa tekstualnu poruku u skladu sa HTTPU/SSDP standardom
        
        # Formiranje URL lokacije gde bi teoretski stajao opisni JSON/XML fajl uredjaja
        location = f"http://{self.local_ip}:{self.port}/{self.uuid}.json"
        
        if method == "NOTIFY":
            # NOTIFY salje sam aktuator celoj mrezi (Multicast) da ih obavesti o svom stanju (dolazak/odlazak)
            return (
                f"NOTIFY * HTTP/1.1\r\n"
                f"HOST: 239.255.255.250:1900\r\n"
                f"NT: {self.type}\r\n"              # Notification Type -> tip koji kontroler trazi i filtrira
                f"NTS: {nts}\r\n"
                f"USN: {self.uuid}\r\n"
                f"FRIENDLY-NAME: {self.name}\r\n"
                f"LOCATION: {location}\r\n"
                f"CACHE-CONTROL: max-age={self.timeout}\r\n"
                f"\r\n"
            ).encode()      # Pretvara obican string u niz bajtova, jer se kroz mrezu salju samo bajtovi
            
        elif method == "RESPONSE":
            # RESPONSE se salje direktno kontroleru (Unicast) iskljucivo kao odgovor na njegov zahtev M-SEARCH
            return (
                f"HTTP/1.1 200 OK\r\n"
                f"ST: {self.type}\r\n"              # Search Target -> tip servisa koji je kontroler trazio
                f"USN: {self.uuid}\r\n"
                f"FRIENDLY-NAME: {self.name}\r\n"
                f"LOCATION: {location}\r\n"
                f"CACHE-CONTROL: max-age={self.timeout}\r\n"
                f"\r\n"
            ).encode()

    def send_notify(self, alive=True):
        # Kreira i prikazuje NOTIFY paket na multicast adresu
        # Ako je alive=True, salje se "ssdp:alive", u suprotnom "ssdp:byebye"
        
        status = "ssdp:alive" if alive else "ssdp:byebye"
        msg = self._create_message("NOTIFY", nts=status)
        
        # Otvaramo UDP socket (SOCK_DGRAM oznacava UDP protokol, jer SSDP radi preko UDP-a)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        
        # Saljemo bajtove na multicast adresu i port 1900
        sock.sendto(msg, self.mcast_group)
        print(f"[{self.name}] NOTIFY poslat: {status}")
        # Socket se zatvara automatski po zavrsetku funkcije, oslobadjajuci resurse operativnog sistema

    def listen_for_search(self):
        # Funkcija koja konstantno slusa port 1900. Ako kontroler pokrene pretragu mreze pomocu M-SEARCH,
        # ova funkcija to hvata i salje mu direktan odgovor
        # Mora da radi u posebnoj niti da ne bi blokirala ostatak programa
    
        # UDP socket za slusanje
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        
        # SO_REUSEADDR omogucava da vise programa na istom racunaru slusa port 1900 (i senzor i aktuator)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', 1900))
        
        # struct.pack pretvara IP adresu i sistemsku konstantu INADDR_ANY u 8 bajtova koje kernel operativnog sistema razume
        mreq = struct.pack("4sl", socket.inet_aton('239.255.255.250'), socket.INADDR_ANY)

        # Propustanje paketa sa multicast grupe do socket-a
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        
        while self.running:
            try:
                # Postavljamo timeout od 1 sekunde na funkciju recvfrom
                # Bez ovoga, recvfrom bi uvek blokirao program i ne bismo mogli bezbedno da ugasimo nit
                sock.settimeout(1.0)
                data, addr = sock.recvfrom(1024)        # Cekamo mrezni paket velicine do 1024 bajta
                
                # Provera da li primljeni paket u sebi sadrzi kljucnu rec M-SEARCH
                if b"M-SEARCH" in data:
                    print(f"[{self.name}] Odgovaram na M-SEARCH od {addr}")
                    msg = self._create_message("RESPONSE")
                    sock.sendto(msg, addr)              # Odgovor se salje direktno na adresu kontrolera koji je trazio pretragu -> Unicast
            except socket.timeout:
                continue

    def on_connect(self, client, userdata, flags, rc):
        # Aktivira se automatski pri uspesnom povezivanju na MQTT broker
        
        if rc == 0:

            print(f"[{self.name}] Uspesno povezan na MQTT broker. Pretplacujem se na {self.mqtt_topic}...")
            
            # Najsigurnije je subscribe raditi unutar on_connect
            # Povezivanje na MQTT request teme, gde ce kontroler slati zahteve
            
            client.subscribe(self.mqtt_topic)
            client.subscribe(self.topic_device_request)         # Tema za informacije o samom uredjaju
            client.subscribe(self.topic_property_request)
            client.subscribe(self.licni_komandni_topic)

            print(f"[{self.name}] Slusam na: {self.mqtt_topic}, {self.topic_device_request} i {self.topic_property_request}")
        else:
            print(f"[{self.name}] Greska pri povezivanju na MQTT, kod: {rc}")

    def start_motor(self, cilj):
        # Pozadinska nit koja simulira postepeno otvaranje ili zatvaranje
        # Mora biti pozadinska, kako ne bi blokirala mrezne odgovore klijenta

        # Racuna se koliko se procenata promeni za 1 sekundu rada motora
        korak = 100 / self.full_travel_time

        print(f"[{self.name}] Motor je pokrenut. Vreme hoda: {self.full_travel_time}s.")
        
        while True:
            with self.state_lock:

                posalji_finalni_status = False   # Signalizira kada je zavrseno kretanje i potrebno je obavestiti kontrolera
                akcija_status = ""
                # simulacija kvara
                # if random.random() < 0.05:     
                #     print(f"\n[!!!] MEHANIČKI KVAR: Motor na [{self.name}] se iznenada zaglavio na {round(self.position_percent, 1)}%!")
                    
                #     self.last_action = "STOPPED"
                #     self.state = "ERROR"

                #     self.ssdp_aktivan = False
                #     self.send_notify(alive=False)

                #     # posalji poruku kontroleru da je doslo do kvara na aktuatoru
                #     failure_odgovor = {
                #         "response_type": "StatusUpdate",
                #         "id": self.uuid,
                #         "name": self.name,
                #         "status": "ERROR",
                #         "action": "MOTOR_FAILURE",
                #         "position_percent": round(self.position_percent, 1),
                #         "vreme": time.time()
                #     }
                    
                #     topic_statusa = f"home/status/{self.tip_uredjaja}/{self.uuid}"
                #     self.mqtt_client.publish(topic_statusa, json.dumps(failure_odgovor))

                #     # pokreni novu nit koja ce oziveti motor nakon odredjenog broja sekundi
                #     threading.Thread(target=self._automatska_popravka, args=(10,), daemon=True).start()

                #     break

                if self.last_action == "STOPPED":
                    print(f"[{self.name}] Motor je prevremeno zaustavljen.")
                    break
                    
                if self.last_action == "OPENING":
                    if self.position_percent > cilj:
                        self.position_percent = max(0, self.position_percent - korak)
                        print(f"[{self.name}] Otvaranje... Trenutna pozicija: {round(self.position_percent, 1)}%")
                    else:
                        self.position_percent = cilj
                        self.last_action = "STOPPED"
                        print(f"[{self.name}] USPESNO OTVORENO! Dostignuto {self.position_percent}%")
                        posalji_finalni_status = True    # Treba obavestiti kontrolera 
                        akcija_status = "OPEN_FINISHED"
                        
                elif self.last_action == "CLOSING":
                    if self.position_percent < cilj:
                        self.position_percent = min(100, self.position_percent + korak)
                        print(f"[{self.name}] Zatvaranje... Trenutna pozicija: {round(self.position_percent, 1)}%")
                    else:
                        self.position_percent = cilj
                        self.last_action = "STOPPED"
                        print(f"[{self.name}] USPESNO ZATVORENO! Dostignuto {self.position_percent}%")
                        posalji_finalni_status = True    # Treba obavestiti kontrolera 
                        akcija_status = "CLOSE_FINISHED"

                # Posalji ishod akcije kontroleru
                if posalji_finalni_status:
                    finalni_odgovor = {
                        "response_type": "StatusUpdate",
                        "id": self.uuid,
                        "name": self.name,
                        "status": "OK",
                        "action": akcija_status,
                        "position_percent": round(self.position_percent, 1),
                        "vreme": time.time()
                    }

                    # Prema specifikaciji, saljemo na home/status/shutter/uuid ili home/status/awning/uuid
                    topic_statusa = f"home/status/{self.tip_uredjaja}/{self.uuid}"
                    self.mqtt_client.publish(topic_statusa, json.dumps(finalni_odgovor))
                    print(f"[{self.name}] STATUS POSLAT na {topic_statusa}: {akcija_status} ({round(self.position_percent, 1)}%)")
                    break
                        
            time.sleep(1)       # Motor radi sekundu po sekundu

    def on_message(self, client, userdata, msg):
        # Callback funckija
        # Automatski je pokrece Paho MQTT biblioteka kada sa MQTT brokera stigne nova poruka na temu na koju je aktuator pretplacen

        # Uzimanje topic-a
        topic = msg.topic

        try:

            # Ucitavanje poruke (dekodiranje binarnog paketa u tekst -> JSON format -> Python recnik)
            payload = json.loads(msg.payload.decode())

            # Provera sa koje teme stize poruka
            if topic == "home/actuators/device/request":    # Kontroler trazi informacije o samom uredjaju (GetDevInfo), aktuator odgovara sa informacijama

                odgovor = {
                    "response_type":"RespondDevInfo",
                    "name":self.name,
                    "uuid":self.uuid,
                    "status":self.state,
                }

                self.mqtt_client.publish("home/actuators/device/response", json.dumps(odgovor))

                print(f"[{self.name}] Poslat odgovor za GetDevInfo")
            
            elif topic == "home/actuators/property/request":    # Kontroler trazi informacije o polozaju roletni/tendi
                
                odgovor = {
                    "response_type":"RespondPropertyInfo",
                    "name":self.name,
                    "uuid":self.uuid,
                    "status":self.state,
                    "position_percent":self.position_percent,
                    "last_action" : self.last_action  
                }

                self.mqtt_client.publish("home/actuators/property/response", json.dumps(odgovor))

                print(f"[{self.name}] Poslat odgovor za GetPropertyInfo (Pozicija: {self.position_percent}%)")

            # Ako stigne nesto na generalnu temu ili bas konkretno za taj uredjaj
            elif topic == self.mqtt_topic or topic == self.licni_komandni_topic:

                # Provera da li je aktivan akutator
                if self.state == "ERROR":
                    print(f"[{self.name}] ODBIJENO: Komanda ignorisana jer je uredjaj trenutno POKVAREN/U KVARU!")
                    
                    odgovor_odbitak = {
                        "response_type": "CommandResponse",
                        "id": self.uuid,
                        "name": self.name,
                        "status": "ERROR_DEVICE_MALFUNCTION",
                        "action": "COMMAND_REJECTED",
                        "position_percent": self.position_percent
                    }
                    self.mqtt_client.publish(f"home/actuators/property/response", json.dumps(odgovor_odbitak))
                    return      # Izlazak 
  
                akcija = payload.get("action")
                target_pozicija = payload.get("target_position")
                vreme_komande = payload.get("vreme", "unknown")

                print(f"\n[!!! MQTT KOMANDA] Stigla naredba: {akcija} (Poslato u: {vreme_komande})")
                
                odgovor = None

                with self.state_lock:

                    if akcija in ["close", "ZATVORI", "CLOSE"]:     # Ukoliko je potrebno zatvoriti/spustiti skroz roletne

                        if self.position_percent == 100:

                            print(f"[{self.name}] Uredjaj je vec potpuno zatvoren (100%).")

                            # Posalji odgovor na komandu kontroleru
                            odgovor = {
                                "response_type": "CommandResponse",
                                "id": self.uuid,
                                "name": self.name,
                                "status": "OK",
                                "action": "ALREADY_CLOSED",
                                "position_percent": 100
                            }

                        else:

                            self.last_action = "CLOSING"

                            # Pokrecemo simulaciju kretanja ka 100% u posebnoj niti
                            threading.Thread(target=self.start_motor, args=(100,), daemon=True).start()

                            if self.tip_uredjaja == "shutter":
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": "CLOSING_STARTED",
                                    "position_percent": self.position_percent
                                    }
                            else:
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": "OPENING_STARTED",
                                    "position_percent": self.position_percent
                                    }

                    elif akcija in ["open", "OTVORI", "OPEN"]:      # Ukoliko je potrebno skroz otvoriti 
                        
                        if self.position_percent == 0:
                            print(f"[{self.name}] Uredjaj je vec potpuno otvoren (0%).")
                            
                            odgovor = {
                                "response_type": "CommandResponse",
                                "id": self.uuid,
                                "name": self.name,
                                "status": "OK",
                                "action": "ALREADY_OPEN",
                                "position_percent": 0
                            }

                        else:
                            self.last_action = "OPENING"

                            # Pokrecemo simulaciju kretanja ka 0% u posebnoj niti
                            threading.Thread(target=self.start_motor, args=(0,), daemon=True).start()

                            if self.tip_uredjaja == "shutter":
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": "OPENING_STARTED",
                                    "position_percent": self.position_percent
                                }
                            else:
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": "CLOSING_STARTED",
                                    "position_percent": self.position_percent
                                }
                    elif akcija == "MOVE":
                    
                    # 0% je skroz otvoreno
                    # 100% je skroz zatvoreno
                    # Ako treba da se poveca procenat, onda se spusta
                    # Ako treba da se smanji procenat, onda se podize
                        
                        if target_pozicija is not None:

                            if target_pozicija > self.position_percent:

                                self.last_action = "CLOSING"

                                if self.tip_uredjaja == "shutter":
                                    akcija_ispis = "CLOSING_TO_TARGET"
                                else:       # za awning (tendu)
                                    akcija_ispis = "OPENING_TO_TARGET"

                                threading.Thread(target=self.start_motor, args=(target_pozicija,), daemon=True).start()
                                
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": akcija_ispis,
                                    "position_percent": self.position_percent
                                }

                            elif target_pozicija < self.position_percent:
                                self.last_action = "OPENING"

                                if self.tip_uredjaja == "shutter":
                                    akcija_ispis = "OPENING_TO_TARGET"
                                else:       # za awning (tendu)
                                    akcija_ispis = "CLOSING_TO_TARGET"

                                threading.Thread(target=self.start_motor, args=(target_pozicija,), daemon=True).start()

                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": akcija_ispis,
                                    "position_percent": self.position_percent
                                }

                            else:
                                odgovor = {
                                    "response_type": "CommandResponse",
                                    "id": self.uuid,
                                    "name": self.name,
                                    "status": "OK",
                                    "action": "ALREADY_AT_TARGET",
                                    "position_percent": self.position_percent
                                }

                        else:
                            odgovor = {"id": self.uuid, "status": "ERROR", "message": "Missing target_position"}

                    elif akcija in ["stop", "ZAUSTAVI", "STOP"]:

                        print(f"[{self.name}] Primljena komanda za hitno zaustavljanje!")
                        self.last_action = "STOPPED"
                        
                        odgovor = {
                            "response_type": "CommandResponse",
                            "id": self.uuid,
                            "status": "OK",
                            "name": self.name,
                            "action": "STOPPED",
                            "position_percent": self.position_percent
                        }

                    else:
                        print(f"[{self.name}] Nepoznata akcija ili akcija nije podrzana: {akcija}")
                        odgovor = {
                            "response_type": "CommandResponse",
                            "id": self.uuid,
                            "name": self.name,
                            "status": "ERROR - UNKNOWN COMMAND",
                            "action": "NOT_CHANGED",
                            "position_percent": self.position_percent
                        }

                    self.mqtt_client.publish(f"home/actuators/property/response", json.dumps(odgovor))  

        except Exception as e:
            print(f"[GRESKA] Neuspesno parsiranje komande: {e}")

    def _automatska_popravka(self, sekundi_do_popravke):
        # Spava odredjeno vreme
        time.sleep(sekundi_do_popravke)
        
        with self.state_lock:
            self.state = "online"
            self.ssdp_aktivan = True
            print(f"\n[UREDJAJ] Uredjaj [{self.name}] se uspesno RESTARTOVAO i popravio! Ponovo je onlajn.")
            
            # Odmah saljemo alive preko SSDP-a da kontroler vidi da se aktuator vratio
            self.send_notify(alive=True)
            
            popravka_odgovor = {
                "response_type": "StatusUpdate",
                "id": self.uuid,
                "name": self.name,
                "status": "OK",
                "action": "DEVICE_RECOVERED",
                "position_percent": round(self.position_percent, 1),
                "vreme": time.time()
            }
            topic_statusa = f"home/status/{self.tip_uredjaja}/{self.uuid}"
            self.mqtt_client.publish(topic_statusa, json.dumps(popravka_odgovor))

    def run(self):
        # Glavna funkcija za pokretanje rada aktuatora. Spaja SSDP i MQTT u jednu celinu

        # POKRETANJE SSDP-a -> pravi se nova nit za slusanje M-SEARCH zahteva
        # daemon=True oznacava da je nit pozadinska
        # Ako se ugasi glavni program, gasi se i ova nit automatski
        threading.Thread(target=self.listen_for_search, daemon=True).start()
        
        # POKRETANJE MQTT-a -> povezujemo se na lokalni Mosquitto broker koji radi na portu 1883
        self.mqtt_client.connect("localhost", 1883, 60)

        # loop_start() pokrece novu pozadinsku nit unutar Paho biblioteke koja, sve vreme, odrzava vezu sa brokerom
        self.mqtt_client.loop_start() 
        
        print(f"--- Aktuator {self.name} spreman i slusa {self.mqtt_topic} ---")
        
        try:
            # GLAVNA PETLJA -> heartbeat (javlja da li je tu)
            while self.running:
                # Svakih X sekundi aktuator salje NOTIFY poruke mrezi
                # To je neophodno jer kontroler u svojoj "network_monitor" listi brise uredjaje ako se ne jave na vreme
                if self.ssdp_aktivan:              # Pre je bilo send_notify direktno
                    self.send_notify(alive=True)

                time.sleep(self.interval)       # Pauza pre sledeceg javljanja
                
        except KeyboardInterrupt:
            # Gasenje programa sa Ctrl + C
            print(f"\n[GASENJE] Gasim aktuator {self.name}...")
            self.running = False
            
            # Kontroler hvata "ssdp:byebye" i odmah menja status uredjaja u OFFLINE, bez cekanja timeout-a
            self.send_notify(alive=False)
            
            # Zaustavljanje MQTT pozadinske niti i raskidanje veze sa brokerom
            self.mqtt_client.loop_stop()
            self.mqtt_client.disconnect()

if __name__ == "__main__":
    import sys
    
    # Provera da li je korisnik prosledio putanju do JSON fajla
    if len(sys.argv) < 2:
        print("Greska: Mora se proslediti JSON konfiguracioni fajl! Primer:")
        print("python3 actuator.py json_files/actuator_awning.json")
        sys.exit(1)
        
    # Otvaranje i ucitavanje JSON fajla prosledjenog kroz terminal
    with open(sys.argv[1], 'r') as f:
        conf = json.load(f)
    
    # Inicijalizacija klase sa ucitanim podacima
    akt = SSDPAktuator(conf)

    akt.run()