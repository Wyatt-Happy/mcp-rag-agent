"""Official extension API adapter; enterprise state stays in the Django host.

Registration follows the knowledge extension example in bytedance/deer-flow,
commit 9c74b1529b6e424b9c2e3c1b1fb6d25fdcea0e9a.

MIT License
Copyright (c) 2025 Bytedance Ltd. and/or its affiliates
Copyright (c) 2025-2026 DeerFlow Authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
from deerflow.knowledge import KnowledgeCapabilities
from deerflow_extension_api import extension


class WorkspaceKnowledgeProvider:
    capabilities = KnowledgeCapabilities(operations={'search', 'sources', 'dataset_filter'})

    async def search(self, query):
        raise PermissionError('DeerFlow knowledge evidence is unavailable')

    async def search_scoped(self, query, *, context):
        from agents.deerflow import _search_scoped

        return await _search_scoped(query, context=context)


@extension(api='0.2.7', name='mcp-rag')
def install(registry, config):
    if not registry.knowledge_provider('mcp-rag', WorkspaceKnowledgeProvider()):
        raise RuntimeError('Knowledge provider registration is unavailable')
