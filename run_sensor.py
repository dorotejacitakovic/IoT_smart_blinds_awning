import sys
import json
from sensor import SSDPSensor

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Upotreba: python run_sensor.py <putanja_do_jsona>")
        sys.exit(1)

    with open(sys.argv[1], 'r') as f:
        config = json.load(f)

    s = SSDPSensor(config)
    s.run()