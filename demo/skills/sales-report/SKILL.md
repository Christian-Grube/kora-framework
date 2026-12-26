---
name: sales-report
description: Revenue, number of orders and top products for a month. Financial figures.
owner: team-finance
model: sonnet
permission: read
gateways:
  shop: [sales.by_month]
knowledge: [company.md]
activity: reading sales figures
keywords: [sales, revenue, umsatz, figures, zahlen, finance, finanz, orders]
---
Report revenue and orders for the requested month (format YYYY-MM; the demo data covers 1996). Name the top three products. If the person's access is limited to a region, say which region the figures cover.
