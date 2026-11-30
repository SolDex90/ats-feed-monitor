"""Check boards through the official verifiers: args like workday:nvidia|wd5|NVIDIAExternalCareerSite"""
import asyncio, sys
sys.path.insert(0, "src")
from ci.http import PoliteClient
from ci.resolve import verify

async def main(args):
    async with PoliteClient() as c:
        for a in args:
            ats, token = a.split(":", 1)
            ok, info = await verify.VERIFIERS[ats](c, token, "us")
            print(f"{ats}:{token} ok={ok} info={ {k: v for k, v in info.items() if k != 'board_name'} }", flush=True)
asyncio.run(main(sys.argv[1:]))
