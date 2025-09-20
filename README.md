# Flask To‑Do App

Jednoduchá aplikácia na správu úloh (To‑Do list) napísaná vo Flasku.

## Inštalácia a spustenie v PyCharm

1. Otvor tento priečinok v PyCharm-e.
2. PyCharm sa spýta, či chceš vytvoriť **virtualenv** – potvrď.
3. V konzole PyCharm-u spusti:
   ```bash
   pip install -r requirements.txt
   ```
4. Nastav **Run Configuration**:
   - Script path: `app.py`
   - Parameters: *(nechaj prázdne)*
   - Working directory: priečinok projektu
   - Python interpreter: ten, čo si práve vytvoril (venv)
5. Spusti program (Shift+F10 alebo zelený ▶ vpravo hore).
6. Otvor v prehliadači [http://127.0.0.1:5000](http://127.0.0.1:5000)

## Spustenie testov
```bash
python app.py test
```
