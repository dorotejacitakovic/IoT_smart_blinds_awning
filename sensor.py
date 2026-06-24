import socket
import threading
import time
import struct
import random
import paho.mqtt.client as mqtt
import json

class SSDPSensor:
    def __init__(self, config_data):

        # Podaci izvuceni iz JSON konfiguracije
        self.uuid = config_data['uuid']
        self.type = config_data['type']
        self.name = config_data['name']
        self.port = config_data['network']['port']
        self.interval = config_data['network']['ssdp_interval']
        self.timeout = config_data['network']['ssdp_timeout']
        self.battery = config_data['state']['battery']
        self.state = config_data['state']['status']

        # Standardna SSDP adresa i port za Multicast
        self.mcast_group = ('239.255.255.250', 1900)
        self.local_ip = socket.gethostbyname(socket.gethostname())

        self.mqtt_topic = config_data['mqtt']['topic']              # Tema na koju senzor redovno salje merenja    
        self.mqtt_client = mqtt.Client(client_id=self.uuid)         # Kreiranje klijenta (uuid -> jedinstvenost na brokeru)
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_message = self.on_message

        # Cuvanje ranga vrednosti senzora
        self.max_value = config_data['values_range']['max']
        self.min_value = config_data['values_range']['min']

    def on_message(self, client, userdata, msg):
        # Funkcija koja se aktivira kad senzor primi MQTT poruku na temama na koje je pretplacen (subscribed)

        topic = msg.topic

        try:
            payload = json.loads(msg.payload.decode('utf-8'))
        except Exception as e:
            print(f"[GRESKA] Neispravan JSON format: {e}")
            return
        
        # Senzor treba da slusa poruke samo na home/sensors/device/request i home/sensors/property/request
        if topic == "home/sensors/device/request":      # Kontroler je poslao da zeli da zna informacije o samom uredjaju

            # Treba da odgovori sa informacijama o sebi
            odgovor = {
                "response_type":"RespondDevInfo",
                "name":self.name,
                "uuid":self.uuid,
                "status":self.state,
                "battery":self.battery
            }

            print("Poslat odgovor za GetDevInfo")

            self.mqtt_client.publish("home/sensors/device/response", json.dumps(odgovor))

        # Kontroler zahteva trenutno izmerenu vrednost sa senzora
        elif topic == "home/sensors/property/request":
            # Treba da odgovori koja je trenutna vrednost

            # Simulacija merenja na zahtev kontrolera
            if 'obstacle' in self.type:
                # Vraca 0 -> nema prepreke ili 1 -> ima prepreke
                vrednost = random.randint(0, 1)
            else:
                vrednost = round(random.uniform(self.min_value, self.max_value), 2)
                #vrednost = 34
            
            odgovor = {
                "response_type":"RespondPropertyInfo",
                "name":self.name,
                "uuid":self.uuid,
                "value":vrednost
            }

            print("Poslat odgovor za GetPropertyValue")

            self.mqtt_client.publish("home/sensors/property/response", json.dumps(odgovor))

    def on_connect(self, client, userdata, flags, rc):
        # Funkcija se automatski aktivira pri uspostavljanju TCP veze sa MQTT brokerom

        if rc == 0:     # rc -> return code (status konekcije)
            
            print(f"[{self.name}] Uspesno povezan na MQTT broker. Pretplacujem se na topic...")
        
            # Povezivanje na MQTT request teme, gde ce kontroler slati zahteve
            client.subscribe(f"home/sensors/device/request")        # Tema za informacije o samom uredjaju
            client.subscribe(f"home/sensors/property/request")      # Tema za informacije vrednostima koje senzor meri
        
        else:
            print(f"[{self.name}] Greska pri povezivanju na MQTT, kod: {rc}")

    def _create_message(self, method, nts=None):
        # Pravi se tekstualna SSDP poruka prema standardnom formatu

        location = f"http://{self.local_ip}:{self.port}/{self.uuid}.json"       # Lokacija gde se nalazi fajl uredjaja (simulirana adresa)

        if method == "NOTIFY":
            return (
                f"NOTIFY * HTTP/1.1\r\n"
                f"HOST: 239.255.255.250:1900\r\n"
                f"NT: {self.type}\r\n"
                f"NTS: {nts}\r\n"
                f"USN: {self.uuid}\r\n"
                f"FRIENDLY-NAME: {self.name}\r\n"
                f"LOCATION: {location}\r\n"
                f"CACHE-CONTROL: max-age={self.timeout}\r\n"
                f"\r\n"
            ).encode()
        elif method == "RESPONSE":
            return (
                f"HTTP/1.1 200 OK\r\n"
                f"ST: {self.type}\r\n"
                f"USN: {self.uuid}\r\n"
                f"FRIENDLY-NAME: {self.name}\r\n"
                f"LOCATION: {location}\r\n"
                f"\r\n"
            ).encode()

    # Salje poruku na mrezu da je senzor tu (alive) ili da odlazi (byebye)
    def send_notify(self, alive=True):
        status = "ssdp:alive" if alive else "ssdp:byebye"
        msg = self._create_message("NOTIFY", nts=status)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.sendto(msg, self.mcast_group)
        print(f"[{self.name}] Poslat NOTIFY ({status})")

    # Slusa M-SEARCH zahteve kontrolera i odgovara direktno
    # Izvrsava se u zasebnoj niti kako ne bi blokirala ostatak programa
    def listen_for_search(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', 1900))

        # Prikljucenje multicast-u da bi senzor mogao da prima poruke od kontrolera
        mreq = struct.pack("4sl", socket.inet_aton('239.255.255.250'), socket.INADDR_ANY)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        
        while True:
            data, addr = sock.recvfrom(1024)
            if b"M-SEARCH" in data:
                print(f"[{self.name}] Odgovaram na M-SEARCH od {addr}")
                msg = self._create_message("RESPONSE")
                sock.sendto(msg, addr)          # Salje odgovor na IP adresu kontrolera -> Unicast

    # Pokrecemo nit koja slusa M-SEARCH zahteve
    def run(self):
        # Slusa u pozadini kako se ne bi blokiralo slanje NOTIFY poruka
        threading.Thread(target=self.listen_for_search, daemon=True).start()
        print(f"--- {self.name} pokrenut na portu {self.port} ---")

        # Povezivanje na MQTT broker
        self.mqtt_client.connect("localhost", 1883)

        # Pokretanje MQTT-a u pozadini. Upravlja slanjem, primanjem i automatskim odrzavanjem veze u pozadini
        self.mqtt_client.loop_start()

        try:
            while True:
                # Simulacija potrosnje baterije
                if self.battery > 0:
                    if self.battery < 20:
                        print(f"\n[!!!] BATERIJA na uredjaju {self.name} je pala ispod 20%. Promenite bateriju!")
                    self.battery = round(self.battery - 0.5)
                else:
                    self.battery = 0
                    print(f"\n[!!!] BATERIJA je prazna na {self.name}! Senzor se gasi.")

                    self.send_notify(alive=False)

                    break

                # # Simulacija duzeg kvara/spavanja
                # if random.random() < 0.10:                      # Sansa 10% da senzor padne
                #     duzina_kvara = random.randint(15, 25)       # Spavanje izmedju 15 i 25 sekundi
                #     print(f"\n[!!!] SIMULACIJA KVARA: {self.name} prestaje sa slanjem na {duzina_kvara}s...")
                    
                #     # Blokira se rad trenutne niti, senzor nestaje sa mreze jer ne salje NOTIFY niti, podatke
                #     time.sleep(duzina_kvara)
                #     print(f"[>>>] OPORAVAK: {self.name} se vratio u rad.")
                
                # Normalno stanje
                self.send_notify(alive=True)

                # Simulacija merenja
                if 'obstacle' in self.type:
                    vrednost = 1 if random.random() < 0.5 else 0
                else:
                    vrednost = round(random.uniform(self.min_value, self.max_value), 2)
                    #vrednost = 34
            
                json_stanje = {
                    "id": self.uuid,
                    "val": vrednost,
                    "status": "ALIVE"
                }

                # Slanje izmerene vrednosti MQTT brokeru
                self.mqtt_client.publish(self.mqtt_topic, json.dumps(json_stanje))
                print(f"[{self.name}] MQTT Poslato na {self.mqtt_topic}: vrednost {vrednost}\n")
                
                
                # Ceka vreme definisano u JSON-u pre sledeceg slanja/javljanja
                time.sleep(self.interval)

        except KeyboardInterrupt:
            # Gasenje programa -> slanje byebye poruke
            self.send_notify(alive=False)