---
title: "Worked examples"
description: "Choose a complete investigation with a starting point, a request to try and checks for the result."
source: https://clio.iowarp.ai/docs/examples/
---

# Worked examples

Choose a complete investigation with a starting point, a request to try and checks for the result.

Choose a small task that resembles your own work. Each example explains what to
bring, what to ask, what a useful result looks like and how to check it.
Model wording, tool choices and layouts can vary.

- [National Data Platform (NDP) & live streams](docs/data-sources/ndp.md): Search public National Data Platform catalogs, connect institutional Endpoints, sample live streams, and explore worked investigations.
- [From a CAD sketch to live airflow on Ares](docs/examples/wing-airflow.md): A NACA 0012 wing modeled in CadQuery, then an Xcompact3d run on four Ares nodes, rendered live in CLIO by ParaView.
- [Why copper turns CO₂ into fuel](docs/examples/copper-co2.md): A Cu(100) surface with CO₂ and intermediates relaxed with Quantum ESPRESSO on Ares and inspected live in CLIO.
- [How porous is this titanium part? CLIO on a real CT scan](docs/examples/porosity-ti64.md): A real titanium CT scan study run by CLIO on a compute cluster, from initial estimate to final report.
- [Computational chemistry with Alembic](docs/examples/chemistry.md): An imaginary mode played in the 3D viewer, a conformer edited by hand, a reaction energy across xTB, MACE and DFT, and XANES of magnetite.
- [Explore a hurricane in HDF5 data](docs/examples/hdf5-paraview.md): Track Hurricane Helene in public ERA5 files, see its clouds in ParaView and share a time-linked dashboard.
- [Train a hybrid quantum classifier](docs/examples/hybrid-qml.md): A hybrid quantum-classical model and classical baseline with the IBM Quantum plugin, showing noisy device behavior.
- [Build a paper twin](docs/examples/paper-twin.md): Declare checks before recomputing a paper's claims, inspect what follows and what is unstated, and share the study cleanly.
- [Research a question in depth](docs/examples/deep-research.md): A deep research run on lossy compression for HDF5: named researchers, quote and critic checks, and a sourced report.
- [Follow a branched study](docs/examples/branched-study.md): Competing strategies tested in parallel branches, with every claim traced to its underlying runs.
- [Map Gray-Scott self-replicating spots](docs/examples/gray-scott-study.md): A recorded reaction-diffusion study: fourteen pre-declared evidence checks test invariants, grid refinement, and a spectral solver, with failed checks shaping the answer.

## Before you start

Have a working [CLIO installation](docs/install.md) and [model connection](docs/connect-a-model.md).
Use a separate project folder for an example, and keep original research data
outside the example until you are comfortable with the workflow.

Once you have a result, continue to [check its sources](docs/memory.md#checking-where-a-number-came-from),
[work with workspace files](docs/working-with-files.md), or [save and share your conversation](docs/sessions.md#save-or-share-the-conversation).
