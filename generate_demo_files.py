import csv
import random
from datetime import date, timedelta
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "sample-data"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def generate() -> None:
    rng = random.Random(42)

    products = [
        (1, "Cloud Analytics Pro", "Software", 420.0, 140.0),
        (2, "Data Connector Hub", "Software", 260.0, 90.0),
        (3, "Enterprise Support Pack", "Services", 650.0, 220.0),
        (4, "BI Dashboard Starter", "Software", 180.0, 55.0),
        (5, "Migration Workshop", "Services", 950.0, 380.0),
        (6, "Edge Sensor Kit", "Hardware", 310.0, 185.0),
        (7, "Telemetry Gateway", "Hardware", 540.0, 310.0),
        (8, "Compliance Audit Suite", "Services", 780.0, 260.0),
    ]

    with (OUT_DIR / "products.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["product_id", "product_name", "category", "unit_price", "unit_cost"])
        w.writerows(products)

    regions = ["North", "South", "East", "West"]
    segments = ["Enterprise", "Mid-Market", "SMB"]
    customers = []
    for cid in range(101, 125):
        customers.append(
            (
                cid,
                f"Account_{cid}",
                regions[(cid - 101) % len(regions)],
                segments[(cid - 101) % len(segments)],
                (date(2025, 1, 15) + timedelta(days=(cid - 101) * 18)).isoformat(),
            )
        )

    with (OUT_DIR / "customers.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["customer_id", "customer_name", "region", "segment", "signup_date"])
        w.writerows(customers)

    # 6 months of orders: July 2026 -> December 2026 with a realistic Oct dip & Nov/Dec rebound
    month_configs = [
        (2026, 7, 24, 1.00),
        (2026, 8, 28, 1.12),
        (2026, 9, 32, 1.25),
        (2026, 10, 22, 0.88),  # Intentional October dip for trend analysis
        (2026, 11, 36, 1.38),
        (2026, 12, 34, 1.45),
    ]

    orders = []
    order_id = 1001
    for year, month, count, multiplier in month_configs:
        max_day = 28 if month != 12 else 11
        for _ in range(count):
            cust = rng.choice(customers)
            prod = rng.choice(products)
            qty = rng.randint(1, 5)
            discount = rng.choice([0.0, 0.0, 0.05, 0.10, 0.15])
            gross = round(prod[3] * qty * (1 - discount) * multiplier, 2)
            # ~14% refunded or cancelled so KB Net Revenue rule truly changes results!
            status_roll = rng.random()
            if status_roll < 0.86:
                status = "completed"
            elif status_roll < 0.94:
                status = "refunded"
            else:
                status = "cancelled"

            order_dt = date(year, month, rng.randint(1, max_day)).isoformat()
            orders.append((order_id, cust[0], prod[0], order_dt, cust[2], qty, discount, gross, status))
            order_id += 1

    with (OUT_DIR / "orders.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "order_id",
                "customer_id",
                "product_id",
                "order_date",
                "region",
                "quantity",
                "discount_rate",
                "order_amount",
                "status",
            ]
        )
        w.writerows(orders)

    kb_text = """# Official Business KPI Definitions & Analytics Rules

## 1. Net Revenue
- **Definition:** Net Revenue is the sum of `order_amount` ONLY for orders where `status = 'completed'`.
- **Exclusions:** Orders with `status = 'refunded'` or `status = 'cancelled'` MUST be excluded from Net Revenue calculations.
- **Gross Revenue:** Sum of `order_amount` across all orders regardless of status.

## 2. Gross Margin
- **Formula:** `SUM(order_amount - (quantity * unit_cost))` on completed orders only.
- **Target Margin:** Healthy gross margin is above 55%.

## 3. October 2026 Operational Note
- In October 2026, a temporary billing gateway outage in the East and South regions caused a short-term dip in order volume.
- A promotional campaign in November 2026 drove strong recovery across Enterprise accounts.

## 4. Key Account Classification
- **VIP Account:** Any customer generating more than $5,000 in cumulative Net Revenue over the reporting period.
"""
    (OUT_DIR / "business_kpi_rules.md").write_text(kb_text.strip() + "\n", encoding="utf-8")
    print(f"Generated demo files successfully in: {OUT_DIR}")


if __name__ == "__main__":
    generate()