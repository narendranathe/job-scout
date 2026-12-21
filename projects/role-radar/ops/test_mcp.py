"""Exercise the published API through the actual stdio client/server protocol."""
from pathlib import Path
import asyncio
import sys
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client

async def verify():
    args=StdioServerParameters(command=sys.executable,args=[str(Path(__file__).with_name('tools_server.py'))])
    async with stdio_client(args) as streams,ClientSession(*streams) as session:
        await session.initialize()
        assert {t.name for t in (await session.list_tools()).tools}=={'search_roles','verify_index'}
        result=await session.call_tool('verify_index',{})
        assert not result.isError and result.structuredContent['audit']['decision']=='READY'
        result=await session.call_tool('search_roles',{'track':'data','keywords':'SQL'})
        assert not result.isError and result.structuredContent['matches']
        assert all('SQL' in (str(j['skills'])+j['title']+j['location']+j['company']).upper()
                   for j in result.structuredContent['matches'])
        assert (await session.call_tool('search_roles',{'track':'data','keywords':'https://example.com'})).isError
        print('MCP PASS: two read tools, approved index, search and input rejection')

asyncio.run(verify())

