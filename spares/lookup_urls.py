"""Адреса ограниченного поиска складских позиций и номенклатуры."""

from django.urls import path

from .lookup_views import InventoryStockLookupView, SpareLookupView, StockLookupView


app_name = 'lookups'
urlpatterns = [
    path('stock/', StockLookupView.as_view(), name='stock'),
    path('inventory-stock/', InventoryStockLookupView.as_view(), name='inventory_stock'),
    path('spares/', SpareLookupView.as_view(), name='spares'),
]
