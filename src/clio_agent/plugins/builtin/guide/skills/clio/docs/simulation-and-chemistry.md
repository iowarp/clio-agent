---
title: "Simulation, CAD, and chemistry"
description: "Run parametric CAD (CadQuery), CFD and finite-element solvers, ParaView 3D visualization, and Quantum ESPRESSO / DFT chemistry calculations with CLIO."
source: https://clio.iowarp.ai/docs/simulation-and-chemistry/
---

# Simulation, CAD, and chemistry

Run parametric CAD (CadQuery), CFD and finite-element solvers, ParaView 3D visualization, and Quantum ESPRESSO / DFT chemistry calculations with CLIO.

CLIO pairs code execution and remote HPC compute with domain plugins for parametric CAD, continuum simulation, 3D scientific visualization, and atomistic/quantum chemistry.

## Parametric CAD and CFD

- **CadQuery & OpenSCAD:** Generate parametric 3D geometry (airfoils, brackets, microfluidic channels, enclosures), export STEP/STL meshes, and inspect rendered views in the side panel.
- **Meshing & CFD:** Set up boundary conditions, run solvers locally or submit multi-node jobs to a cluster via [Remote compute](docs/compute/overview.md), extract lift/drag/pressure coefficients, and compare design variants side by side.
- See the worked example: [Design a wing with CLIO](docs/examples/wing-airflow.md).

## Quantum chemistry and DFT

- **Quantum ESPRESSO & ASE:** Build slab and molecular structures, verify pseudopotentials and convergence cutoffs, run pilot relaxations before committing cluster hours, and stream atomic frames live into CLIO as ionic steps progress.
- **NEB barriers & electronic structure:** Track reaction pathways, energies, and charge densities with full provenance back to the input decks and cluster job IDs.
- See the worked example: [Why copper turns CO₂ into fuel](docs/examples/copper-co2.md).

## 3D visualization with ParaView

CLIO integrates with **ParaView** (local or remote `pvserver`) to load VTK/Exodus/HDF5 field data, apply slices, streamlines, and isosurfaces, and render publication-quality stills or interactive views directly into your conversation.

- See the worked example: [HDF5 and ParaView visualization](docs/examples/hdf5-paraview.md).

## Next steps

- [Remote compute](docs/compute/overview.md): Submit heavy CFD and DFT jobs to Slurm clusters and cloud GPUs.
- [Quantum computing (IBM Quantum)](docs/ibm-quantum.md): Build and run Qiskit circuits on IBM Quantum backends.
