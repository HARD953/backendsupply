from django.contrib import admin

from .models import (ApiClient, ApiUsage, AuditLog, AvailabilityCheck, Brand, Client, ComplianceDossier, CreditLine,
                     CreditRepayment, DuplicateCandidate, FinancingDossier, FinancingPartner, LanfiaScore, Mandate, MerchantEvent,
                     Payment, Route, RouteStop, Segment, TrackedProduct, Visit)


class ReadOnlyAdmin(admin.ModelAdmin):
    """Journaux immuables : consultation seulement."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MerchantEvent)
class MerchantEventAdmin(ReadOnlyAdmin):
    list_display = ['occurred_at', 'point_of_sale', 'type', 'summary', 'source', 'actor']
    list_filter = ['type', 'source']
    search_fields = ['point_of_sale__merchant_id', 'point_of_sale__name', 'summary']


@admin.register(AuditLog)
class AuditLogAdmin(ReadOnlyAdmin):
    list_display = ['at', 'user', 'action', 'model', 'object_label']
    list_filter = ['action', 'model']


@admin.register(ApiUsage)
class ApiUsageAdmin(ReadOnlyAdmin):
    list_display = ['at', 'api_client', 'endpoint', 'status_code']


@admin.register(Visit)
class VisitAdmin(admin.ModelAdmin):
    list_display = ['visited_at', 'point_of_sale', 'agent', 'purpose', 'outlet_status', 'distance_m', 'within_geofence']
    list_filter = ['purpose', 'outlet_status', 'within_geofence']


@admin.register(AvailabilityCheck)
class AvailabilityCheckAdmin(admin.ModelAdmin):
    list_display = ['checked_at', 'point_of_sale', 'product', 'status', 'price_observed', 'visibility', 'evidence']
    list_filter = ['status', 'evidence', 'product__brand']


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ['reference', 'order', 'point_of_sale', 'amount', 'method', 'provider', 'status', 'created_at', 'paid_at']
    list_filter = ['status', 'method', 'provider']
    search_fields = ['reference', 'provider_reference']


@admin.register(CreditLine)
class CreditLineAdmin(admin.ModelAdmin):
    list_display = ['point_of_sale', 'limit', 'term_days', 'status', 'updated_at']
    list_filter = ['status']
    search_fields = ['point_of_sale__name', 'point_of_sale__merchant_id']


@admin.register(CreditRepayment)
class CreditRepaymentAdmin(admin.ModelAdmin):
    list_display = ['reference', 'point_of_sale', 'amount', 'method', 'status', 'created_at', 'paid_at']
    list_filter = ['status']
    search_fields = ['reference', 'provider_reference']


@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin):
    list_display = ['name', 'client', 'key_prefix', 'active', 'last_used_at']
    readonly_fields = ['key_prefix', 'key_hash']


for model in (Client, Mandate, Brand, TrackedProduct, DuplicateCandidate, Segment, Route, RouteStop, LanfiaScore,
              FinancingPartner, FinancingDossier, ComplianceDossier):
    admin.site.register(model)


from .models import AiRecommendation, AiRun  # noqa: E402


@admin.register(AiRun)
class AiRunAdmin(ReadOnlyAdmin):
    list_display = ('created_at', 'client', 'trigger', 'status', 'model', 'input_tokens', 'output_tokens', 'cost_usd')
    list_filter = ('status', 'trigger', 'client')


@admin.register(AiRecommendation)
class AiRecommendationAdmin(admin.ModelAdmin):
    list_display = ('title', 'client', 'priority', 'owner', 'status', 'decided_by', 'created_at')
    list_filter = ('status', 'priority', 'owner', 'client')
