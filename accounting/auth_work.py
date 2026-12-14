"""Keep expensive identity work off the event loop with a small shared pool."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from weakref import WeakKeyDictionary

_executor = ThreadPoolExecutor(max_workers=4,thread_name_prefix='identity')
_limits = WeakKeyDictionary()


async def run(function,*args,**kwargs):
    loop=asyncio.get_running_loop()
    limit=_limits.setdefault(loop,asyncio.Semaphore(8))
    async with limit:
        return await loop.run_in_executor(_executor,partial(function,*args,**kwargs))
