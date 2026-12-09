# Emergency Rescue Network Optimizer (Pune)
1. `python3 server.py`   (Python 3.8+, no pip install)
2. Open http://localhost:8000
First run downloads Pune's roads, hospitals, fire & ambulance stations from OpenStreetMap (1-3 min, needs internet).
Data is cached in `data/` (JSON + SQLite `rescue.db`); later runs start instantly. Delete `data/` to re-download.
Frontend: static/ (Leaflet + OSM tiles) | Backend: server.py REST API | Database: SQLite

Login: open the app, choose 'Create account', then log in. Passwords are stored as salted PBKDF2 hashes; sessions last 7 days.
