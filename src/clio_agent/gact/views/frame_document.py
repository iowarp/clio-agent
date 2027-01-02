"""The outer document of a view: a relay between the app and the plugin's page.

It holds the page's frame and passes messages, and nothing else: no address of CLIO's, no
token, nothing of the person's. Between the app and this document a message travels as
``{opening, message}`` (:mod:`clio_agent.gact.views.protocol`); the page sends and receives
the bare message. Each side is known by the window a message comes from, because a document
without an origin has none to check.
"""

from __future__ import annotations

import base64
import hashlib
from html import escape

__all__ = ["FRAME_ALLOWS", "SCRIPT_SOURCE", "STYLE_SOURCE", "frame_document"]

#: What every page may do that a browser keeps from a document of another origin: start sound and
#: video by itself, show its video on the whole screen or in a small window of its own, and put text
#: in the clipboard just after the person clicked or typed in it, which ``execCommand("copy")`` gives
#: any frame anyway. What is in the clipboard no page may read. The app's frame around this one
#: passes on the same. The microphone and the camera are not here: a browser
#: gives neither to a document without an origin, so CLIO opens them for a page (``clio/media``).
FRAME_ALLOWS = "autoplay *; fullscreen *; picture-in-picture *; clipboard-write *"

_STYLE = (
    "html,body{margin:0;height:100%;overflow:hidden}iframe{display:block;border:0;"
    "width:100%;height:100%}"
)

# The frame is made here, so the relay listens before the page can speak. The walk is a loop
# over a set: a page may send a message that contains itself.
_SCRIPT = """
(() => {
  const { opening, page, title } = document.body.dataset;
  const frame = document.createElement('iframe');
  const buffers = (message) => {
    const seen = new Set([message]);
    const found = [];
    for (const value of seen) {
      if (value instanceof ArrayBuffer) found.push(value);
      else if (Array.isArray(value) || Object.prototype.toString.call(value) === '[object Object]')
        for (const item of Object.values(value))
          if (item !== null && typeof item === 'object') seen.add(item);
    }
    return found;
  };
  addEventListener('message', ({ source, data }) => {
    if (source !== null && source === frame.contentWindow) {
      if (data === null || typeof data !== 'object') return;
      try {
        parent.postMessage({ opening, message: data }, '*', buffers(data));
      } catch {
        // It holds something only its sender can use, such as a port.
        const id = typeof data.id === 'string' || typeof data.id === 'number' ? data.id : null;
        frame.contentWindow.postMessage({ jsonrpc: '2.0', id, error: {
          code: -32602, message: 'the message cannot be passed on',
          data: { reason: 'invalid_request' } } }, '*');
      }
    } else if (source === parent && data !== null && typeof data === 'object'
        && data.opening === opening && data.message !== null && typeof data.message === 'object') {
      frame.contentWindow.postMessage(data.message, '*', buffers(data.message));
    }
  });
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.allow = 'ALLOWS';
  frame.referrerPolicy = 'no-referrer';
  frame.title = title;
  frame.src = page;
  document.body.append(frame);
})();
""".replace("ALLOWS", FRAME_ALLOWS)


def _source(text: str) -> str:
    digest = hashlib.sha256(text.encode()).digest()
    return f"sha256-{base64.b64encode(digest).decode()}"


#: What the outer document's content policy allows: exactly its own script and style.
SCRIPT_SOURCE = _source(_SCRIPT)
STYLE_SOURCE = _source(_STYLE)


def frame_document(*, opening: str, page: str, title: str) -> str:
    """The outer document of one opening.

    Args:
        opening: The opening's id, named in every envelope.
        page: The full address of the plugin's page.
        title: The view's title, read out for the frame.
    """
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f'<body data-opening="{escape(opening)}" data-page="{escape(page)}" '
        f'data-title="{escape(title)}"><script>{_SCRIPT}</script></body></html>'
    )
