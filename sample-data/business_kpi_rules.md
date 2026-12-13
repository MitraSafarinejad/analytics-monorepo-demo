# Official Business KPI Definitions & Analytics Rules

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
