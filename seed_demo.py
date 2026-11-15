"""A believable week of exports for the dashboard."""

from __future__ import annotations

import json
import random

from app.config import load_settings
from app.database import clear, init_db
from app.engine import Engine

random.seed(11)

settings = load_settings()
init_db(settings.database_path)
clear(settings.database_path)
for folder in (settings.incoming_dir, settings.processed_dir, settings.quarantine_dir):
    for path in folder.iterdir():
        if path.is_file() and path.name != ".gitkeep":
            path.unlink()

engine = Engine(settings)
FIRST = ["Anna", "Mark", "Dana", "Ivan", "Lena", "Omar", "Aigul", "Pavel", "Sara", "Timur", "Nina", "Erik"]
LAST = ["Stone", "Green", "Ray", "Bell", "Fox", "Khan", "Sadykova", "Orlov", "Lind", "Abenov", "Brook", "Vance"]


def customers(count: int, start: int, broken: dict[int, str] | None = None) -> str:
    lines = ["customer_id,name,email,balance,signup_date"]
    for index in range(count):
        first, last = random.choice(FIRST), random.choice(LAST)
        row = [str(start + index), f"{first} {last}", f"{first.lower()}.{last.lower()}{index}@example.com",
               f"{random.uniform(0, 900):.2f}", f"2026-0{random.randint(1, 9)}-{random.randint(10, 28)}"]
        problem = (broken or {}).get(index)
        if problem == "email":
            row[2] = row[2].replace("@", " at ")
        elif problem == "date":
            row[4] = row[4].replace("-", "/")
        elif problem == "negative":
            row[3] = "-" + row[3]
        elif problem == "nan":
            row[3] = "NaN"
        elif problem == "duplicate":
            row[0] = str(start + index - 1)
        elif problem == "name":
            row[1] = ""
        lines.append(",".join(row))
    return "\n".join(lines) + "\n"


def send(name: str, content: str | bytes) -> None:
    data = content.encode("utf-8") if isinstance(content, str) else content
    result = engine.process(engine.stage(name, data))
    print(f"{result['status']:<12} {name}")


send("customer_export_monday.csv", customers(42, 1000))
send("customer_export_tuesday.csv", customers(140, 2000, {7: "email", 31: "date", 32: "duplicate", 64: "nan", 98: "negative", 121: "name"}))
send("inventory_export_tuesday.json", json.dumps({"items": [
    {"sku": f"SKU-{100 + n}", "product_name": f"Item {n}", "quantity": random.randint(0, 80), "unit_price": round(random.uniform(1, 90), 2)}
    for n in range(36)
]}))
send("customer_export_wednesday.csv", customers(60, 3000))
send("customer_export_wednesday_resent.csv", (settings.processed_dir / "customer_export_wednesday.csv").read_text("utf-8"))
send("customer_export_thursday.csv", "customer_id,name,email,balance,signup_date\n")
send("customer_export_excel.csv", customers(12, 4000).replace("Aigul", "Айгүл").encode("cp1251", errors="replace"))
send("inventory_export_thursday.csv", "sku,product_name,unit_price\nSKU-1,Cable,4.50\nSKU-2,Plug,2.10\n")
send("payroll_march.xlsx", "not a supported file")
send("customer_export_friday.csv", customers(85, 5000, {12: "email", 13: "email"}))
send("inventory_export_friday.csv", "sku,product_name,quantity,unit_price\n" + "\n".join(
    f"SKU-{n},Part {n},{random.randint(0, 50)},{random.uniform(1, 40):.2f}" for n in range(1, 58)
) + "\n")

print("Demo week created. Start the dashboard: python run.py")
