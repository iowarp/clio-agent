**The exact Gray–Scott update conserves the combined total of U and V at $$F=k=0$$ if the diffusion steps conserve mass. I couldn’t verify your simulation itself.**

Lean verified that a simultaneous explicit Euler step preserves $$\sum_i(U_i+V_i)$$ in exact arithmetic on a finite uniform grid. The reaction removes exactly as much U as it adds to V in each cell, and the proof assumes that each species’ diffusion contributions sum to zero over the grid. See [GrayScottConservation.lean](artifact://artifact_576c2fba397c468ab43e2e6d7bc38755).

I found the Lean model but no runnable simulation in the workspace. Share the code or its path so I can check the boundary and update logic and measure any drift in the total.
