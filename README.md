# agentic-runner

Generic runner for **agentic workflows**. Loads a `workflow.yaml`, starts
all declared agents up front, drives stages over **AgentBus**, and writes
artifacts and a summary to a per-run directory.

Workflows themselves live in separate packages that build container images
`FROM` the runner base image.

## Quick start

```powershell
python -m runner.cli run /path/to/your/workflow.yaml `
  --input /path/to/your/inputs.yaml `
  --run-dir /path/to/your/run
```

## Documentation

| Section | Location |
| --- | --- |
| User manual (quickstart, reference, agent guide, troubleshooting) | [docs/manual/](docs/manual/README.md) |
| Architecture overview | [docs/designs/arch-overview.md](docs/designs/arch-overview.md) |
| Product and functional requirements | [docs/requirements/](docs/requirements/README.md) |
| Acceptance test plan | [docs/testplans/acceptance-test-plan.md](docs/testplans/acceptance-test-plan.md) |
