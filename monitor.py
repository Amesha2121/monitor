"""
Smart Environmental Monitoring System
Raspberry Pi / VM Edge Script

- Reads sensor data from Arduino over serial
- Saves readings to MySQL database
- Applies edge analytics rules
- Sends commands back to Arduino
- Exposes Flask web API for dashboard

Run with:
    python3 monitor.py
"""

import serial
import mysql.connector
import time
from datetime import datetime
from flask import Flask, jsonify, request
import threading

# ── Configuration ────────────────────────────────────────────────
SERIAL_PORT  = '/dev/ttyACM0'
BAUD_RATE    = 9600

DB_HOST      = 'feenix-mariadb-web.swin.edu.au'
DB_USER      = 's105954908'
DB_PASSWORD  = 'dv5g8dstaq'       # Replace with your actual password
DB_NAME      = 's105954908_db'

FLASK_PORT   = 5000

# ── Global serial connection ─────────────────────────────────────
ser = None

# ── Flask app ────────────────────────────────────────────────────
app = Flask(__name__)

# ────────────────────────────────────────────────────────────────
# Database helpers
# ────────────────────────────────────────────────────────────────
def get_db():
    return mysql.connector.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME
    )

def save_reading(temperature, co2, tvoc, buzzer, led):
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute("""
            INSERT INTO sensor_readings (temperature, co2, tvoc, buzzer, led)
            VALUES (%s, %s, %s, %s, %s)
        """, (temperature, co2, tvoc, buzzer, led))
        db.commit()
        cursor.close()
        db.close()
    except Exception as e:
        print(f"[DB ERROR] {e}")

def get_thresholds():
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute("SELECT rule_name, threshold FROM alert_rules")
        rows = cursor.fetchall()
        cursor.close()
        db.close()
        return {row[0]: row[1] for row in rows}
    except Exception as e:
        print(f"[DB ERROR] {e}")
        return {'co2_threshold': 1000, 'temp_threshold': 28}

def update_threshold(rule_name, value):
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute("""
            UPDATE alert_rules SET threshold = %s WHERE rule_name = %s
        """, (value, rule_name))
        db.commit()
        cursor.close()
        db.close()
    except Exception as e:
        print(f"[DB ERROR] {e}")

# ────────────────────────────────────────────────────────────────
# Serial helpers
# ────────────────────────────────────────────────────────────────
def send_command(cmd):
    """Send a 2-byte command to Arduino e.g. 'B1', 'L0'"""
    global ser
    if ser and ser.is_open:
        ser.write(cmd.encode())
        print(f"[SERIAL] Sent: {cmd}")

def parse_line(line):
    """
    Parse CSV line from Arduino
    Format: T:20.12,C:415,V:2,B:0,L:0
    Returns dict or None if invalid
    """
    try:
        parts = line.strip().split(',')
        data = {}
        for part in parts:
            key, val = part.split(':')
            data[key.strip()] = float(val.strip())
        return data
    except:
        return None

# ────────────────────────────────────────────────────────────────
# Main serial reading loop
# ────────────────────────────────────────────────────────────────
def serial_loop():
    global ser
    while True:
        try:
            ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=2)
            print(f"[SERIAL] Connected to {SERIAL_PORT}")
            time.sleep(2)  # Wait for Arduino to reset

            while True:
                raw = ser.readline().decode('utf-8', errors='ignore').strip()

                if not raw or raw.startswith('ERR'):
                    if raw:
                        print(f"[ARDUINO] {raw}")
                    continue

                data = parse_line(raw)
                if not data:
                    continue

                temperature = data.get('T', 0)
                co2         = int(data.get('C', 0))
                tvoc        = int(data.get('V', 0))
                buzzer      = int(data.get('B', 0))
                led         = int(data.get('L', 0))

                print(f"[DATA] Temp:{temperature:.1f}C  CO2:{co2}ppm  TVOC:{tvoc}ppb  Buzzer:{buzzer}  LED:{led}")

                # ── Save to database ──
                save_reading(temperature, co2, tvoc, buzzer, led)

                # ── Edge analytics rules ──
                # Fetch latest thresholds from database
                thresholds = get_thresholds()
                co2_limit  = thresholds.get('co2_threshold', 1000)
                temp_limit = thresholds.get('temp_threshold', 28)

                # Rule 1: CO2 too high → buzzer on
                if co2 > co2_limit:
                    send_command('B1')
                    print(f"[RULE] CO2 {co2} > {co2_limit} ppm — buzzer ON")
                else:
                    send_command('B0')

                # Rule 2: Temperature too high → LED on
                if temperature > temp_limit:
                    send_command('L1')
                    print(f"[RULE] Temp {temperature} > {temp_limit}C — LED ON")
                else:
                    send_command('L0')

        except serial.SerialException as e:
            print(f"[SERIAL ERROR] {e} — retrying in 5 seconds")
            time.sleep(5)
        except Exception as e:
            print(f"[ERROR] {e}")
            time.sleep(2)

# ────────────────────────────────────────────────────────────────
# Flask API routes (used by web dashboard)
# ────────────────────────────────────────────────────────────────

@app.route('/api/latest')
def api_latest():
    """Return the most recent sensor reading"""
    try:
        db = get_db()
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT * FROM sensor_readings
            ORDER BY recorded_at DESC LIMIT 1
        """)
        row = cursor.fetchone()
        cursor.close()
        db.close()
        if row:
            row['recorded_at'] = str(row['recorded_at'])
        return jsonify(row or {})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/history')
def api_history():
    """Return last 50 readings for charts"""
    try:
        db = get_db()
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT * FROM sensor_readings
            ORDER BY recorded_at DESC LIMIT 50
        """)
        rows = cursor.fetchall()
        cursor.close()
        db.close()
        for row in rows:
            row['recorded_at'] = str(row['recorded_at'])
        return jsonify(rows)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/stats')
def api_stats():
    """Return min, max, average for all sensors"""
    try:
        db = get_db()
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT
                ROUND(MIN(temperature), 2) as temp_min,
                ROUND(MAX(temperature), 2) as temp_max,
                ROUND(AVG(temperature), 2) as temp_avg,
                MIN(co2)                   as co2_min,
                MAX(co2)                   as co2_max,
                ROUND(AVG(co2), 0)         as co2_avg,
                MIN(tvoc)                  as tvoc_min,
                MAX(tvoc)                  as tvoc_max,
                ROUND(AVG(tvoc), 0)        as tvoc_avg
            FROM sensor_readings
        """)
        row = cursor.fetchone()
        cursor.close()
        db.close()
        return jsonify(row or {})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/rules')
def api_rules():
    """Return current alert thresholds"""
    try:
        db = get_db()
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM alert_rules")
        rows = cursor.fetchall()
        cursor.close()
        db.close()
        for row in rows:
            row['updated_at'] = str(row['updated_at'])
        return jsonify(rows)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/rules/update', methods=['POST'])
def api_rules_update():
    """Update an alert threshold from the dashboard"""
    try:
        data      = request.get_json()
        rule_name = data.get('rule_name')
        threshold = float(data.get('threshold'))
        update_threshold(rule_name, threshold)
        return jsonify({'status': 'ok', 'rule_name': rule_name, 'threshold': threshold})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/control', methods=['POST'])
def api_control():
    """Send a command to Arduino from the dashboard"""
    try:
        data = request.get_json()
        cmd  = data.get('command')  # e.g. "B1", "L0"
        if cmd in ['B0', 'B1', 'L0', 'L1']:
            send_command(cmd)
            return jsonify({'status': 'ok', 'command': cmd})
        return jsonify({'error': 'invalid command'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# ────────────────────────────────────────────────────────────────
# Entry point
# ────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    # Start serial reading in background thread
    serial_thread = threading.Thread(target=serial_loop, daemon=True)
    serial_thread.start()

    # Start Flask web server
    print(f"[FLASK] Starting web server on port {FLASK_PORT}")
    app.run(host='0.0.0.0', port=FLASK_PORT, debug=False)
