---
name: training-curves
description: Show how a model trained, or how a training run is going ("how did it train?", "is it still improving?", "show the loss curves").
---

The run folder holds `train_log.csv` with columns `step`, `split` (`train` or `val`),
`loss` and `lr`, one row per logged step and split.

1. Check the columns and one row of the file before building the view.
2. Call `create_a2ui_surface` with this one component. Replace `WORKSPACE` with the
   workspace and `RUN` with the run folder; `@latest` makes the chart follow the file
   while the run is still writing it.

        {"id": "curves", "component": "clio.chart.v1",
         "dataUri": "artifact://WORKSPACE/RUN/train_log.csv@latest",
         "spec": {"vconcat": [
           {"mark": "line", "height": 260,
            "encoding": {"x": {"field": "step", "type": "quantitative"},
                         "y": {"field": "loss", "type": "quantitative", "scale": {"type": "log"}},
                         "color": {"field": "split", "type": "nominal"}}},
           {"mark": "line", "height": 120,
            "transform": [{"filter": "datum.split == 'train'"}],
            "encoding": {"x": {"field": "step", "type": "quantitative"},
                         "y": {"field": "lr", "type": "quantitative", "title": "learning rate"}}}]}}

3. Below the chart, say in one or two lines where validation loss bottomed out (its
   step and value) and whether it rose after that.

Never redraw the curves as a static image; the chart reads the file by reference.
