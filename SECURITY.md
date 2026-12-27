# Security

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button (Security tab) rather than in a public issue.

Design notes: the reference implementation runs workers as threads in one process. Workers only see gateway tools, never credentials, but for production, isolate workers per process or container, each with its own OS user, keep secrets in a vault, and run gateways with the minimum rights their commands need. See the concept, section 9.

## Checks on every build

The workflow `.github/workflows/security.yml` runs on every push and pull request, and every night:

- **bandit** on `kora/`: a finding of medium severity and medium confidence or above fails the build.
- **gitleaks** over the whole git history: any secret fails the build. Made-up test values are listed in `.gitleaksignore`.
- **pip-audit against the OSV database** for KORA and every extra (postgres, hana, bedrock, vertex) installed in a clean environment: any known vulnerability fails the build. The nightly run finds vulnerabilities published after a release without a new commit.
