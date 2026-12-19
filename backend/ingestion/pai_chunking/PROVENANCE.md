# PAI-RAG minimal markdown component

Upstream: https://github.com/aigc-apps/PAI-RAG
Commit: `bd84ac17b1125814cae0f4e6dc8054bbc1d64693`.
License: MIT, copied verbatim as `LICENSE`.

| Local file | Original path under integrations/pairag-file/pairag/file/ | Original SHA256 |
|---|---|---|
| parser.py | nodeparsers/pai_markdown_parser.py | 174982e80c0fc93a81e6ec712d9d14084d4b823c4b3ca195292541664d8e927d |
| tree.py | utils/markdown_tree_utils.py | 75a6571baa8779825f4c96d00fda2411e9028fd29c85ae7e3ccbb783473341db |
| image_text.py, one pure formatter only | utils/image_utils.py | 91f95b8c0d4d09ea2297e1aa056d8f3739c569e137f5f7f1798dbcd9b048aad0 |

The upstream markdown tree and structural grouping algorithms are retained.
Changes are local imports and replacement of the eager transformers/Qwen model
token counter with the application's existing fixed `PinnedTokenizer`. The
caller explicitly supplies LlamaIndex `SentenceSplitter` using that same token
counter; its untrained Punkt sentence callback is constructed directly, so the
unrelated global NLTK helper never downloads resources at runtime. Character
budgets remain readable for historical configurations without a token snapshot.

No FileParser, positional coordinate interpolation, model loading, image
download or platform service code is copied. `__init__.py` is the local thin
source adapter: public `get_nodes_from_documents` output must map to exact
source text slices. Original block punctuation is escaped on input so markdown
cannot reinterpret or drop source characters; only whitespace normalization is
permitted for alignment.
`tree.py` therefore renders mistletoe `EscapeSequence` spans as their literal
character; upstream returned an empty string for them, which dropped every
escaped punctuation mark and failed exact source mapping.
It rejects non-whitespace text loss, invented content, out-of-budget slices or
missing source coverage, retaining existing provider block coordinates.
