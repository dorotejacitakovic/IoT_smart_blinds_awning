# IoT Smart Blinds and Awnings System

An advanced, event-driven Internet of Things (IoT) system designed to automate and manually control smart window shutters and outdoor awnings. The system dynamically adapts to environmental changes using a robust sensor network, ensuring optimal ambient conditions and proactive safety management with minimal user intervention.

# System architecture

1. Central Controler - The brain of the system that processes incoming sensor telemetry, handles the state machine for operational modes, evaluates command hierarchies, and issues hardware instructions
2. Sensors - 5 sensors for environmental factors in real-time
    * Light Intensity Sensor
    * Ambient Temperature Sensor 
    * Wind Speed Anemometer
    * Rain Detector
    * Infrared Obstacle Sensor
3. Hardware actuators - Simulated motor control modules for blinds and awnings that compute physical displacement percentage metrics
4. Application - Simulation of application in terminal, for user experience
5. A graphical dashboard providing system state visualization, real-time push notifications, and overriding manual control


# Networking and Communication Protocols
- System uses SSDP protocol and Mqtt protocol

1. SSDP protocol
* Multicast Discovery - Upon boot, sensors and actuators broadcast "NOTIFY" packets via UDP to the standard multicast group "239.255.255.250:1900"
* Mapping - The controller intercepts these discovery messages, parses "NT/ST" headers, filters non-IoT devices, and maps unique device "UUID" tokens directly to their assigned dynamic IP addresses
* Device Shutdown - "KeyboardInterrupt" forces devices to broadcast an "ssdp:byebye" message. This instantly triggers an "OFFLINE" state change within the controller's active decision loop without waiting for cached TTL timeouts

2. MQTT protocol
All system telemetry, asynchronous notifications, and hardware execution scripts communicate over an **MQTT Broker** architecture using formatted JSON payloads

* **home/sensors/light/value**
  * **Publisher:** Light Sensor
  * **Subscriber:** Central Controller
  * **Purpose:** Telemetry polled and published every 120 seconds.
* **home/sensors/temperature/value**
  * **Publisher:** Temperature Sensor
  * **Subscriber:** Central Controller
  * **Purpose:** Telemetry polled and published every 120 seconds.
* **home/sensors/wind/value**
  * **Publisher:** Wind Sensor (Anemometer)
  * **Subscriber:** Central Controller
  * **Purpose:** Wind speed calculations published in km/h every 5 seconds.
* **home/sensors/rain/value**
  * **Publisher:** Rain Sensor
  * **Subscriber:** Central Controller
  * **Purpose:** Event-driven hardware interrupt sent upon first moisture detection, followed by a status confirmation heartbeat every 10 seconds.
* **home/sensors/obstacle/value**
  * **Publisher:** IR Obstacle Sensor
  * **Subscriber:** Central Controller
  * **Purpose:** Binary state stream where `0` indicates a clear path and `1` signals a detected physical obstacle.
* **home/actuators/shutter/command**
  * **Publisher:** User Application / Central Controller
  * **Subscriber:** Central Controller / Shutter Actuator
  * **Purpose:** Routing execution commands (`OPEN`, `CLOSE`, `STOP`) for shutter motor simulation.
* **home/actuators/awning/command**
  * **Publisher:** User Application / Central Controller
  * **Subscriber:** Central Controller / Awning Actuator
  * **Purpose:** Routing execution commands (`OPEN`, `CLOSE`, `STOP`) for awning motor simulation.
* **home/actuators/+/state**
  * **Publisher:** Actuators
  * **Subscriber:** Central Controller
  * **Purpose:** Continuous health monitoring and diagnostic tracking of peripheral hardware.
* **home/app/obavestenja**
  * **Publisher:** Central Controller
  * **Subscriber:** User Application
  * **Purpose:**  Returning list of devices and their states, values, etc.
* **home/app/command**
  * **Publisher:** User Application
  * **Subscriber:**  Central Controller 
  * **Purpose:**  Publishing commands from user application to controller.

# Control Logic
  The central controller coordinates automated and user-defined actions through a state machine featuring five distinct operating modes:

* **AUTO MODE:** The baseline automated operational state. The system autonomously commands shutters and awnings based on periodic sensor inputs and scheduled time constraints.
* **MANUAL MODE:** Triggered explicitly via the user dashboard or implicitly by sending a direct movement command. This activates a **60-minute manual override timer** (configured to 60 seconds in the test environment) that temporarily forces the system to ignore ambient light and temperature changes, preventing immediate automated reversal.
* **SAFE MODE:** The highest priority safety override state. It automatically triggers lockdown conditions (fully lowering shutters and retracting awnings) during critical weather anomalies, device hardware faults, or unexpected MQTT/network connection drops. In this mode, user inputs are programmatically blocked until environmental safety conditions are restored.
* **NIGHT MODE:** A localized schedule or light-intensity driven state that automatically closes shutters and retracts awnings once ambient lux values drop below a preset baseline.
* **AWAY MODE:** A user-activated profile that overrides default automation routines to simulate residential activity for enhanced security.