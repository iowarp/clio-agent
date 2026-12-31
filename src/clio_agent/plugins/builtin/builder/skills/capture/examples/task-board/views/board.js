import { connect } from './@clio/view-kit.js';

const [status, shown, title, tasks, posts] = ['status', 'shown', 'title', 'tasks', 'posts'].map(
  (id) => document.getElementById(id),
);
const view = await connect();

const line = (text) => Object.assign(document.createElement('li'), { textContent: text });
const said = ({ task, who, done }) =>
  `${task}: ${done ? `done by ${who || 'nobody'}` : who ? `${who} is at work` : 'free'}`;

// The board now, and again after each record any of the agents writes to it.
view.follow(
  'board',
  {},
  ({ value }) => {
    status.textContent = value ? '' : 'No board yet. Ask CLIO to share work between agents.';
    shown.hidden = !value;
    if (value) {
      title.textContent = value.title;
      tasks.replaceChildren(...value.tasks.map((row) => line(said(row))));
      posts.replaceChildren(
        ...value.posts.map(({ who, task, text }) => line(`${who || 'CLIO'} on ${task}: ${text}`)),
      );
      view.state([value.title, ...value.tasks.map(said), `${value.posts.length} posts`]);
    } else view.state(['There is no board yet']);
    view.ready();
  },
  (error) => {
    status.textContent = error.message;
    view.ready();
  },
);
