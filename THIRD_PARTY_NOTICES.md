# Third-party notices

Workbench source is distributed under the [MIT license](LICENSE). The client libraries shipped in [teach_me/web/vendor](teach_me/web/vendor) retain their respective licenses. Keep the license files and the notices embedded in the distributions with redistributed copies.

| Shipped asset | Project | License text |
| --- | --- | --- |
| `marked.min.js` | [Marked](https://github.com/markedjs/marked) | [Marked license and notices](teach_me/web/vendor/LICENSE-marked) |
| `purify.min.js` | [DOMPurify](https://github.com/cure53/DOMPurify) | [Apache-2.0](teach_me/web/vendor/LICENSE-DOMPurify), one of the two licenses offered upstream |
| `highlight.min.js` and language definitions for Dart, Dockerfile, PowerShell | [highlight.js](https://github.com/highlightjs/highlight.js) | [BSD-3-Clause](teach_me/web/vendor/LICENSE-highlightjs) |
| `mermaid.min.js` | [Mermaid](https://github.com/mermaid-js/mermaid) | [MIT](teach_me/web/vendor/LICENSE-mermaid) and bundled notices in the distribution |

Runtime and build dependencies are resolved separately from [uv.lock](uv.lock) and [terminal/Cargo.lock](terminal/Cargo.lock). Workbench does not distribute AI command-line clients, model weights, accounts or Tailscale. Use of those services is subject to their own terms.
