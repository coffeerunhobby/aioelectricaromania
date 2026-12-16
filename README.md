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
from aioelectricaromania.parser import parse_invoices, parse_readings

async with aiohttp.ClientSession() as session:
    client = ElectricaApiClient("user@example.com", "password", session)
    for point in client.extract_points(await client.async_get_hierarchy()):
        invoices = parse_invoices(await client.async_get_invoices(point.client_code))
        readings = parse_readings(await client.async_get_readings(point.client_code, point.nlc))
        print(point.address, [i.total for i in invoices if i.is_unpaid], readings[-1:])
    await client.close()
```

The client returns the API's answers as they are; `aioelectricaromania.parser` turns
them into the models (`Invoice`, `Payment`, `Reading`, `PointData`).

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
