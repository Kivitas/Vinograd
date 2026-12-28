# Security Policy

## Reporting a vulnerability

Please report vulnerabilities privately. Do not open a public issue or pull request for a security problem.

Use GitHub private vulnerability reporting for this repository:

1. Go to the repository's **Security** tab.
2. Select **Report a vulnerability** (Security Advisories).
3. Describe the issue, the affected component, and steps to reproduce.

Maintainers will acknowledge the report, discuss it with you in the private advisory, and coordinate a fix and disclosure there.

## Supported versions

Only the latest `main` branch is supported. Security fixes land on `main`; there are no maintained release branches.

## Scope note

Vinograd is a ground simulation experiment. It is not flight software, and it is not certified for use in any safety-critical or real-hardware control role. The default build contains no hardware output. Serial and Linux sysfs output exist only in an opt-in hardware build and require `--hardware --ack` at a TTY with full interlocks; see [docs/safety.md](docs/safety.md). Reports about the simulation, offline review tooling, safety controls, and the build and CI setup are welcome.
