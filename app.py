import paho.mqtt.client as mqtt
import json
import time
import threading
import sys

class App:
    def __init__(self):
        
        # Smestamo uredjaje koje nam kontroler posalje
        self.trenutni_uredjaji = {}
        self.lista_sa_kontrolera = threading.Event()

        # Cekanje detaljnog izvestaja sa kontrolera
        self.detalji_sa_kontrolera = threading.Event()
        self.tekst = ""

        self.potvrda_komande = threading.Event()

        # Inicijalizacija MQTT
        self.client = mqtt.Client(client_id="App")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.safe_mode  = False

    def on_connect(self, client, userdata, flags, rc):
        if rc == 0:

            # Aplikacija se pretplacuje na temu na kojoj kontroler objavljuje spisak svih uredjaja
            self.client.subscribe("home/app/device_list")
            self.client.subscribe("home/app/system_details")

            self.client.subscribe("home/app/obavestenja")
            self.client.subscribe("safeMode")

        else:
            print("Greska pri povezivanju na MQTT broker.")
            sys.exit(1)

    def on_message(self, client, userdata, msg):

        global uredjaji_lista, izvestaj_sistema

        if msg.topic == "safeMode":
            print("\n================================================================")
            print("UPOZORENJE: DETEKTOVAN PREJAK VETAR -> SISTEM JE USAO U SAFE MODE!")
            print("Roletne se spustaju na 100%")
            print("=================================================================")

            self.safe_mode = True

        if msg.topic == "home/app/obavestenja":
            try:
                payload = json.loads(msg.payload.decode('utf-8'))
                if payload.get("tip") == "NOTIFIKACIJA":
                    tekst = payload.get("tekst", "")
                    print("\n" + "*" * 76)
                    print(f"{tekst}")
                    print("*" * 76 + "\n")

                    self.potvrda_komande.set()
            except Exception as e:
                print(f"Greska: {e}")

        if msg.topic == "home/app/device_list":
            self.trenutni_uredjaji = json.loads(msg.payload.decode('utf-8'))

            # Flag = True -> podaci su stigli i moze da se nastavi sa radom
            self.lista_sa_kontrolera.set()

        elif msg.topic == "home/app/system_details":
            podaci = json.loads(msg.payload.decode('utf-8'))
            self.tekst = podaci.get("tekst", "Greska pri ucitavanju detalja.")
            self.detalji_sa_kontrolera.set()        # Glavna nit koja ceka ispis

    def run(self):
        try:
            self.client.connect("localhost", 1883, 60)
        except Exception as e:
            print(f"Greska: Mosquitto broker nije pokrenut! {e}")
            sys.exit(1)

        self.client.loop_start()

        # Prvo trazenje liste uredjaja od kontrolera pri paljenju
        self.client.publish("home/app/command", json.dumps({"app_command": "GET_DEVICES"}))
        time.sleep(0.5)

        while True:
            print("\n╔" + "═"*50 + "╗")
            print(f"║                    OPCIJE                        ║")
            print("╠" + "═"*50 + "╣")
            print(" 1. Skenirajte mrezu (M-SEARCH)")
            print(" 2. Izlistajte detaljna stanja svih uredjaja")
            print(" 3. Prikazite detalje uredjaja na kontroleru")
            print(" 4. Rucno upravljajte uredjajima")
            print(" 5. Podesite vreme budjenja")
            print(" 6. Izaberite MODE sistema")
            print(" 7. (Izlaz)")
            print("╚" + "═"*50 + "╝\n\n")

            izbor = input("Izbor: ")

            if izbor == "1":
                self.client.publish("home/app/command", json.dumps({"app_command": "SCAN"}))
                print("[APLIKACIJA] Zahtev za skeniranje poslat kontroleru.\n")
            
            elif izbor == "2":
                self.lista_sa_kontrolera.clear()
                self.client.publish("home/app/command", json.dumps({"app_command": "GET_DEVICES"}))
                self.lista_sa_kontrolera.wait(timeout=4)      # Ceka se maks 4s da stigne odgovor u 'on_message'

                print("\n" + "="*60)
                print("DETALJNA STANJA SVIH UREDJAJA U KUCI")
                print("="*60)
                
                if not self.trenutni_uredjaji:
                    print("Nema registrovanih uredjaja ili kontroler nije poslao listu.")
                else:
                    # Prolazak kroz sve uredjaje dobijene od kontrolera
                    for uuid, info in self.trenutni_uredjaji.items():
                        marker = "[ONLINE]" if info['status'] == "aktivan" else "[OFFLINE]"
                        print(f"{marker} {info['ime']} ({uuid})")

                        podatak = info.get('zadnji_podaci', 'Cekaju se podaci...')

                        if info['kategorija'] == "Aktuator":
                            if isinstance(podatak, (int, float)):
                                print(f"    ── Polozaj uredjaja: {round(podatak)}% zatvoreno/spusteno")
                            else:
                                print(f"    ── Polozaj uredjaja: {podatak}")
                        
                        elif info['kategorija'] == "Senzor":
                            tip_senzora = uuid.split('-')[0].lower()

                            if isinstance(podatak, (int, float)):
                                if "wind" in tip_senzora:
                                    print(f"    ── Trenutna brzina vetra: {podatak} km/h.")
                                
                                elif "temperature" in tip_senzora:
                                    print(f"    ── Ambijentalna temperatura: {podatak} C.")
                                
                                elif "light" in tip_senzora:
                                    print(f"    ── Nivo osvetljenja: {podatak} lux.")
                                
                                elif "rain" in tip_senzora:
                                    print(f"    ── Kolicina padavina: {podatak} %.")

                                elif "obstacle" in tip_senzora:
                                    status_prepreke = "DETEKTOVANA PREPREKA" if podatak == 1 else "NEMA PREPREKE"
                                    print(f"    ── Fizicka prepreka: {status_prepreke}")
                            else:
                                print(f"    ── Izmerena vrednost: {podatak}")

                        print("-"*60)

            elif izbor == "3":
                #self.client.publish("home/app/command", json.dumps({"app_command": "GET_STATE"}))
                #print("[APLIKACIJA] Zahtev za osvezavanje stanja prikazan kontroleru.")

                self.detalji_sa_kontrolera.clear()
                self.client.publish("home/app/command", json.dumps({"app_command": "GET_STATE"}))
                print("\n[APLIKACIJA] Zahtev za detaljnim osvezavanjem poslat kontroleru. Ceka se odgovor...")

                uspesno = self.detalji_sa_kontrolera.wait(timeout=4)

                if uspesno:
                    print(self.tekst)
                else:
                    print("[GRESKA] Centralni kontroler nije poslao podatke u predvidjenom roku.")

            elif izbor == "4":

                if self.safe_mode == True:
                    print("Ne mozete rucno da pomerate roletne/tende sistem je u SAFE mode-u!")
                    continue

                self.lista_sa_kontrolera.clear()
                self.client.publish("home/app/command", json.dumps({"app_command": "GET_DEVICES"}))
                self.lista_sa_kontrolera.wait(timeout=3.0)

                if not self.trenutni_uredjaji:
                    print("[UPOZORENJE] Nema dostupnih uredjaja.")
                    continue

                # Moguce je upravljati samo aktuatorima, a ne i senzorima
                # Senzori su pasivni uredjaji i mere samo podatke. Njih ne pomeramo, zaustavljamo...
                print("\n--- DOSTUPNI UREDJAJI ZA UPRAVLJANJE ---")
                lista_uuid = []
                brojac = 1

                for uuid, podaci in self.trenutni_uredjaji.items():
                    # Filtriranje -> prikazujemo samo aktuatore
                    if podaci.get('kategorija') == "Aktuator" and podaci.get('status') == "aktivan":
                        print(f"{brojac}. {uuid} ({podaci['ime']})")
                        lista_uuid.append(uuid)
                        brojac += 1
                
                if not lista_uuid:
                    print("[INFO] Na mrezi trenutno nema aktivnih aktuatora (roletni/tendi) za upravljanje.")
                    continue

                #for i, (uuid, podaci) in enumerate(self.trenutni_uredjaji.items(), 1):
                #    print(f"{i}. {uuid} ({podaci['ime']})")
                #    lista_uuid.append(uuid)

                try:
                    indeks = int(input("\nIzaberite broj uredjaja: ")) - 1

                    if indeks < 0 or indeks >= len(lista_uuid):
                        print("Nevalidan izbor!")
                        continue
                    # Selektovanje uredjaja nad kojim ce se vrsiti komande
                    tc_uredjaj = lista_uuid[indeks]
                except ValueError:
                    print("Morate uneti broj!")
                    continue

                print("\nIzaberite akciju: ")
                print("     1. MOVE (Pokreni/Pomeri)")
                print("     2. STOP (Zaustavi)")
                print("     3. OPEN (Otvori)")
                print("     4. CLOSE (Zatvori)")
                
                akcija_izbor = input("Izbor akcije: ")

                akcija = ""
                pozicija = None

                if akcija_izbor == "1":
                    akcija = "MOVE"

                    try:
                        pozicija = int(input("Unesite ciljnu poziciju (0-100%): "))
                        if pozicija < 0 or pozicija > 100:
                            print("Pozicija mora biti izmedju 0 i 100!")
                            continue
                    except ValueError:
                        print("Morate uneti broj!")
                        continue

                elif akcija_izbor == "2": akcija = "STOP"
                elif akcija_izbor == "3": akcija = "OPEN"
                elif akcija_izbor == "4": akcija = "CLOSE"

                else:
                    print("Nepoznata akcija!")
                    continue

                # Pakovanje svih parametara u JSON zahtev za rucno upravljanje hardverom
                zahtev = {
                    "app_command": "HARDWARE_CONTROL",
                    "uuid": tc_uredjaj,
                    "action": akcija,
                    "position": pozicija
                }

                # Slanje komande kontroleru koji ce preuzeti rucnu kontrolu nad tim aktuatorom i aktivirati tajmer zabrane
                self.client.publish("home/app/command", json.dumps(zahtev))
                print(f"[APLIKACIJA] Komanda za {tc_uredjaj} poslata centralnom kontroleru.")

                self.potvrda_komande.clear()
                self.potvrda_komande.wait()
            
            elif izbor == "5":
                try:
                    novi_sat = int(input("Unesite novi sat (0-23): "))
                    novi_minut = int(input("Unesite novi minut (0-59): "))

                    if 0 <= novi_sat <= 23 and 0 <= novi_minut <= 59:

                        zahtev = {
                            "app_command": "SET_WAKE_TIME",
                            "sat": novi_sat,
                            "minut": novi_minut
                        }

                        self.client.publish("home/app/command", json.dumps(zahtev))
                        print("[APLIKACIJA] Zahtev za promenu vremena budjenja poslat kontroleru.")
                    else:
                        print("[GRESKA] Nevalidan unos!")
                except ValueError:
                    print("[GRESKA] Morate uneti broj!")

            elif izbor == "6":
                # Provera postojanja aktuatora
                is_active = False

                for uuid, podaci in self.trenutni_uredjaji.items():
                    if podaci.get('kategorija') == "Aktuator" and podaci.get('status') == "aktivan":
                        is_active = True
                        break

                if not is_active:
                    print("\n[INFO] Promena rezima sistema nije moguca, jer na mrezi nema trenutno aktivnih aktuatora.")
                    continue
                
                print("\nIzaberite novi rezim: ")
                print(" 1. AUTOMATIC")
                print(" 2. NIGHT")
                print(" 3. AWAY")

                mod_izbor = input("Izbor: ")

                novi_mod = ""
                
                if mod_izbor == "1": novi_mod = "AUTOMATIC"
                elif mod_izbor == "2": novi_mod = "NIGHT"
                elif mod_izbor == "3": novi_mod = "AWAY"
                else:
                    print("[GRESKA] Nevalidan izbor!")
                    continue

                zahtev = {
                    "app_command": "SET_MODE",
                    "mode": novi_mod
                }

                self.client.publish("home/app/command", json.dumps(zahtev))
                print(f"[APLIKACIJA] Zahtev za promenu moda u {novi_mod} poslat kontroleru.")

            elif izbor == "7":
                print("Aplikacija se zatvara...")
                self.client.loop_stop()
                self.client.disconnect()
                break

if __name__ == "__main__":
    app = App()
    app.run()