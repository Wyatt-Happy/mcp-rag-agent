"""Pure formatter from PAI-RAG bd84ac17 image_utils.py; MIT, see LICENSE."""
from typing import Optional


def markdown_image_text_to_chunk(image_url: str, alt: Optional[str] = "") -> str:
    if alt:
        return f"![]({image_url})\n图片的描述: {alt}"
    else:
        return f"![]({image_url})\n"
