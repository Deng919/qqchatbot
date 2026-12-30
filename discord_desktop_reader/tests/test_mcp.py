import asyncio

from discord_desktop_reader.mcp import create_server


def test_standalone_mcp_exposes_archive_tools(tmp_path):
    async def list_names():
        server = create_server({"store_path": str(tmp_path / "reader.sqlite"), "sources": []})
        return [tool.name for tool in await server.list_tools()]

    assert asyncio.run(list_names()) == [
        "list_groups",
        "source_health",
        "search_messages",
        "search_shares",
        "get_message_context",
        "update_messages",
        "start_history_tracking",
        "history_tracking_status",
        "stop_history_tracking",
        "download_attachment",
    ]
