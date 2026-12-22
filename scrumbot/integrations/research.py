"""Optional research tools (``pip install 'scrumbot[research]'``, ``RESEARCH_TOOLS_ENABLED=true``).

Web search, Wikipedia and arXiv for technical questions that come up in
refinement. Each tool loads independently and failures are skipped.
"""
from __future__ import annotations

import logging
from typing import List

from langchain_core.tools import BaseTool

logger = logging.getLogger(__name__)


def get_research_tools() -> List[BaseTool]:
    tools: List[BaseTool] = []
    try:
        from langchain_community.tools.ddg_search.tool import DuckDuckGoSearchRun

        tools.append(DuckDuckGoSearchRun())
    except Exception as exc:  # noqa: BLE001
        logger.info("Web search unavailable: %s", exc)
    try:
        from langchain_community.tools.wikipedia.tool import WikipediaQueryRun
        from langchain_community.utilities.wikipedia import WikipediaAPIWrapper

        tools.append(WikipediaQueryRun(api_wrapper=WikipediaAPIWrapper()))
    except Exception as exc:  # noqa: BLE001
        logger.info("Wikipedia unavailable: %s", exc)
    try:
        from langchain_community.tools.arxiv.tool import ArxivQueryRun
        from langchain_community.utilities.arxiv import ArxivAPIWrapper

        tools.append(ArxivQueryRun(api_wrapper=ArxivAPIWrapper()))
    except Exception as exc:  # noqa: BLE001
        logger.info("arXiv unavailable: %s", exc)
    return tools
