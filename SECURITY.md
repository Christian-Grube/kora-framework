# Security

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button (Security tab) rather than in a public issue.

Design notes: the reference implementation runs workers as threads in one process. Workers only see gateway tools, never credentials, but for production, isolate workers per process or container, each with its own OS user, keep secrets in a vault, and run gateways with the minimum rights their commands need. See the concept, section 9.
