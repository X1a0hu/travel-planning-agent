"""Read-only MCP tools. See upstreams.py for configuration and usage conditions."""

from travel_agent.tools.upstreams import SERVER, _call, destination, weather


def main():
    from mcp.server.mcpserver import MCPServer

    server = MCPServer(SERVER)

    @server.tool()
    async def open_meteo_weather(city: str, target_date: str) -> str:
        """Query a Chinese city's daily high and low for a specified ISO date."""
        return await _call(weather, city, target_date)

    @server.tool()
    async def wikidata_destination(city: str) -> str:
        """Look up an unambiguous city entity and its Wikidata description."""
        return await _call(destination, city)

    server.run()


if __name__ == "__main__":
    main()
