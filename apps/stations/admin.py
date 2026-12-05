from django.contrib import admin

from .models import FuelPriceQuote, FuelStation, USPlace


class FuelPriceQuoteInline(admin.TabularInline):
    model = FuelPriceQuote
    extra = 0
    readonly_fields = ("raw_name", "rack_id", "retail_price")


@admin.register(FuelStation)
class FuelStationAdmin(admin.ModelAdmin):
    list_display = (
        "opis_id",
        "name",
        "city",
        "state",
        "country",
        "retail_price",
        "quote_count",
        "geocode_source",
    )
    list_filter = ("country", "state", "geocode_source")
    search_fields = ("opis_id", "name", "city", "address")
    inlines = [FuelPriceQuoteInline]


@admin.register(USPlace)
class USPlaceAdmin(admin.ModelAdmin):
    list_display = ("name", "state", "latitude", "longitude", "population")
    list_filter = ("state",)
    search_fields = ("name", "name_normalized")
