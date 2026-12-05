from django.db import models


class FuelStation(models.Model):
    """Deduplicated truck stop / fuel station indexed by OPIS Truckstop ID."""

    opis_id = models.PositiveIntegerField(unique=True, db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=120, db_index=True)
    state = models.CharField(max_length=10, db_index=True)
    country = models.CharField(max_length=2, default="US", db_index=True)
    rack_id = models.PositiveIntegerField(null=True, blank=True)

    retail_price = models.DecimalField(max_digits=8, decimal_places=4, db_index=True)
    avg_retail_price = models.DecimalField(max_digits=8, decimal_places=4)
    max_retail_price = models.DecimalField(max_digits=8, decimal_places=4)
    quote_count = models.PositiveSmallIntegerField(default=1)

    latitude = models.FloatField(null=True, blank=True, db_index=True)
    longitude = models.FloatField(null=True, blank=True, db_index=True)
    geocode_source = models.CharField(max_length=32, default="pending")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["retail_price", "opis_id"]
        indexes = [
            models.Index(fields=["country", "latitude", "longitude"], name="idx_station_geo"),
            models.Index(fields=["city", "state"], name="idx_station_city_state"),
        ]

    def __str__(self) -> str:
        return f"[{self.opis_id}] {self.name} ({self.city}, {self.state}) - ${self.retail_price}"


class FuelPriceQuote(models.Model):
    """Individual price row preserved from the raw OPIS CSV."""

    station = models.ForeignKey(
        FuelStation, on_delete=models.CASCADE, related_name="quotes"
    )
    raw_name = models.CharField(max_length=255)
    rack_id = models.PositiveIntegerField(null=True, blank=True)
    retail_price = models.DecimalField(max_digits=8, decimal_places=4)

    class Meta:
        ordering = ["retail_price"]

    def __str__(self) -> str:
        return f"OPIS {self.station.opis_id}: ${self.retail_price}"


class USPlace(models.Model):
    """Local US city/town gazetteer for zero-API-call start/finish geocoding."""

    name = models.CharField(max_length=120)
    name_normalized = models.CharField(max_length=120, db_index=True)
    state = models.CharField(max_length=10, db_index=True)
    latitude = models.FloatField()
    longitude = models.FloatField()
    population = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["name_normalized", "state"], name="idx_usplace_lookup"),
        ]
        unique_together = [("name_normalized", "state")]

    def __str__(self) -> str:
        return f"{self.name}, {self.state}"
