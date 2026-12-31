import { connect } from './@clio/view-kit.js';
import {
  Button,
  Checkbox,
  DenseGrid,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  IconButton,
  RefreshIcon,
  Slider,
  StateView,
  ViewKitProvider,
  createElement as h,
  createRoot,
  useEffect,
  useState,
} from './@clio/view-kit-react.js';

const SAMPLES = Array.from({ length: 400 }, (_, index) => ({
  sample: `S-${String(index + 1).padStart(3, '0')}`,
  site: ['Dune', 'Terrace', 'Fan'][index % 3],
  depth_m: ((index * 7) % 60) / 10,
  dry: index % 2 === 0,
}));
const COLUMNS = ['sample', 'site', 'depth_m', 'dry'].map((key) => ({ key, label: key }));

function Bench({ view }) {
  const [site, setSite] = useState(null);
  const [least, setLeast] = useState(0);
  const [dryOnly, setDryOnly] = useState(false);
  const rows = SAMPLES.filter(
    (row) => row.depth_m >= least && (!site || row.site === site) && (!dryOnly || row.dry),
  );
  const reset = () => {
    setSite(null);
    setLeast(0);
    setDryOnly(false);
  };
  useEffect(() => {
    view.state([`Samples shown: ${rows.length}`]);
  }, [view, rows.length]);

  return h(
    'div',
    { className: 'bench' },
    h(
      'div',
      { className: 'bar' },
      h(
        DropdownMenu,
        null,
        h(
          DropdownMenuTrigger,
          { asChild: true },
          h(Button, { variant: 'outline' }, site ?? 'Every site'),
        ),
        h(
          DropdownMenuContent,
          null,
          ['Dune', 'Terrace', 'Fan'].map((name) =>
            h(DropdownMenuItem, { key: name, onSelect: () => setSite(name) }, name),
          ),
        ),
      ),
      h(
        'div',
        { className: 'depth' },
        h('span', null, `At least ${least} m deep`),
        h(Slider, {
          max: 6,
          step: 0.5,
          value: [least],
          onValueChange: ([value]) => setLeast(value),
          thumbProps: () => ({ 'aria-label': 'Least depth' }),
        }),
      ),
      h(
        'label',
        { className: 'dry' },
        h(Checkbox, { checked: dryOnly, onCheckedChange: setDryOnly, 'aria-label': 'Dry only' }),
        'Dry only',
      ),
      h(IconButton, { icon: h(RefreshIcon), label: 'Start over', onClick: reset }),
    ),
    rows.length
      ? h(DenseGrid, { className: 'rows', columns: COLUMNS, label: 'Samples', rows })
      : h(StateView, {
          kind: 'empty',
          title: 'No sample is that deep',
          action: { label: 'Start over', onClick: reset },
        }),
  );
}

const view = await connect();
createRoot(document.getElementById('page')).render(
  h(ViewKitProvider, null, h(Bench, { view })),
);
view.ready();
