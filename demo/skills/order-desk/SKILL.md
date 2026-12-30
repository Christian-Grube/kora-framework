---
name: order-desk
description: Show the list of orders to look through, filter and sort, and single orders. For figures and totals use sales-report.
not_for: Revenue, totals or top products of a month. That is sales-report.
owner: team-sales
model: haiku
permission: read
gateways:
  shop: [orders.list, orders.get]
activity: opening the orders
keywords: [order list, order desk, order book, look through, bestellliste, auftragsliste, auftragsbuch]
---
Open the list of orders with shop orders.list. If the person named a customer, a region, a product, a period, a quantity or an amount, pass it as filters; if they named an order, pass it as sort. If the person asks for one order by its number, open it with shop orders.get.
KORA shows the list or the order to the person directly. You do not see the rows. Answer in one sentence: say what is shown and that they can filter, sort and open an order.
