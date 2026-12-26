---
name: quote-writer
description: Prepare a quote for a customer, with stock check and margin check. The quote waits for approval.
owner: team-sales
model: sonnet
permission: draft
gateways:
  warehouse: [stock.get]
  books: [margin]
  shop: [quote.draft]
knowledge: [rules.md, company.md]
activity: writing a quote
keywords: [quote, angebot, offer]
---
1. Check stock for the product.
2. Check the margin at the intended price. Schools may get up to 10 % discount only if the margin stays at or above the floor.
3. Draft the quote with shop quote.draft. It is not sent; it waits for approval.
Report price, margin, stock and that the quote waits for approval.
