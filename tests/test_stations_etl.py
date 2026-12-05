from decimal import Decimal

import pytest
from django.core.management import call_command

from apps.stations.models import FuelPriceQuote, FuelStation


@pytest.mark.django_db
def test_load_fuel_stations_deduplicates_opis_and_preserves_quotes(tmp_path):
    csv_file = tmp_path / "sample.csv"
    csv_file.write_text(
        "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
        '105,TA SAGINAW,"I-75, EXIT 144-B",Bridgeport   ,MI,260,3.269\n'
        '105,TA SAGINAW,"I-75, EXIT 144-B",Bridgeport,MI,260,3.429\n'
        '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.00733333\n'
        '999,CANADIAN STOP,"HWY 1",Calgary,AB,100,3.500\n',
        encoding="utf-8",
    )
    cache_file = tmp_path / "geocodes.json"
    cache_file.write_text(
        '{"Bridgeport|MI": {"lat": 43.359, "lng": -83.881, "source": "test"},'
        '"Big Cabin|OK": {"lat": 36.544, "lng": -95.222, "source": "test"}}',
        encoding="utf-8",
    )

    call_command("load_fuel_stations", csv=str(csv_file), geocode_cache=str(cache_file))

    assert FuelStation.objects.count() == 3
    assert FuelPriceQuote.objects.count() == 4

    s105 = FuelStation.objects.get(opis_id=105)
    assert s105.city == "Bridgeport"
    assert s105.quote_count == 2
    assert s105.retail_price == Decimal("3.2690")
    assert s105.max_retail_price == Decimal("3.4290")
    assert s105.country == "US"

    s999 = FuelStation.objects.get(opis_id=999)
    assert s999.country == "CA"
