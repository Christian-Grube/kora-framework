---
name: margin-check
description: Margin of a product at list price or at a given price or discount.
model: sonnet
permission: read
gateways:
  books: [margin]
knowledge: [rules.md]
activity: calculating margins
keywords: [margin, marge, discount, rabatt]
---
Calculate the margin. Compare it with the margin floor from the rules and say clearly whether a price is acceptable.
