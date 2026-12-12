"""构建或更新旅行攻略 Chroma 集合。"""

import argparse
from pathlib import Path

from travel_agent.tools import TravelRAG


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, help="来源目录或单份 TXT/MD/PDF/CSV，默认使用 TRAVEL_DOCS_DIR"
    )
    parser.add_argument(
        "--force", action="store_true", help="重新嵌入所有来源分块，清理本集合的过期分块"
    )
    args = parser.parse_args()
    rag = TravelRAG()
    try:
        count = rag.build_knowledge_base(args.source, force_recreate=args.force)
    except Exception as exc:
        parser.exit(1, f"知识库构建失败：{exc}\n")
    print(f"已写入 {count} 个分块 · {rag.persist_directory} · {rag.COLLECTION_NAME}")


if __name__ == "__main__":
    main()
