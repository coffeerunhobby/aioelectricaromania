# aioelectricaromania

Async Python client for Electrica România customer accounts (the API behind
myElectrica). It powers the
[Electrica România](https://github.com/coffeerunhobby/ha-electrica) Home Assistant
integration.

Unofficial; not affiliated with or endorsed by Electrica.

## Usage

```python
import aiohttp
from aioelectricaromania import ElectricaApiClient
from aioelectricaromania.parser import parse_invoices

async with aiohttp.ClientSession() as session:
    client = ElectricaApiClient("user@example.com", "password", session)
    hierarchy = await client.async_get_hierarchy()
    for found in client.extract_points(hierarchy):
        point = await client.async_get_point(found, hierarchy)
        point.invoices = parse_invoices(await client.async_get_invoices(found.client_code))
        print(point.address, point.amount_due, point.latest_reading)
```

`async_get_point` runs its requests at the same time, over one sign-in. Invoices and
payments belong to a client code, which several points can share. The other methods
return the API's answers as they are; `aioelectricaromania.parser` turns them into the
models (`Invoice`, `Payment`, `Reading`).

`async_set_index(nlc, meter_serial, register_code, index)` reports a self-read meter
index. Electrica only accepts it inside the self-reading window
(`PointData.self_read_open(today)`). It returns only when Electrica did not refuse it;
no usable answer raises `ElectricaConnectionError`, since the reading may still have
arrived.

Errors: `ElectricaAuthError` (credentials rejected) and `ElectricaConnectionError`
(unreachable, or no usable answer), both subclasses of `ElectricaError`. Messages
never quote URLs or response bodies, which carry account numbers.

## License

MIT
