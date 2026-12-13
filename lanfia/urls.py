from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (audit, commercial, commercials, field, finance, fleet, graph, home, integrations, intelligence, merchant,
                    messaging, mobile, network, operations, orders, performance, products, sales)

router = DefaultRouter()
# Audit terrain récurrent (dossier FMCG)
router.register('audit/plans', audit.AuditPlanViewSet, basename='audit-plan')
router.register('audit/equipment', audit.EquipmentCheckViewSet, basename='audit-equipment')
# Merchant Graph
router.register('merchants', graph.MerchantViewSet, basename='merchant')
router.register('visits', graph.VisitViewSet, basename='visit')
router.register('duplicates', graph.DuplicateViewSet, basename='duplicate')
router.register('audit-log', graph.AuditLogViewSet, basename='audit-log')
# Clients, mandats, disponibilité
router.register('clients', commercial.ClientViewSet, basename='client')
router.register('mandates', commercial.MandateViewSet, basename='mandate')
router.register('brands', commercial.BrandViewSet, basename='brand')
router.register('tracked-products', commercial.TrackedProductViewSet, basename='tracked-product')
router.register('availability/checks', commercial.AvailabilityCheckViewSet, basename='availability-check')
# Ciblage, tournées, score
router.register('segments', field.SegmentViewSet, basename='segment')
router.register('routes', field.RouteViewSet, basename='route')
router.register('scores', field.ScoreViewSet, basename='score')
# Paiements, financement, conformité, API
router.register('payments', finance.PaymentViewSet, basename='payment')
router.register('financing/partners', finance.FinancingPartnerViewSet, basename='financing-partner')
router.register('financing/dossiers', finance.FinancingDossierViewSet, basename='financing-dossier')
router.register('credit/lines', finance.CreditLineViewSet, basename='credit-line')
router.register('credit/repayments', finance.CreditRepaymentViewSet, basename='credit-repayment')
router.register('compliance/dossiers', finance.ComplianceDossierViewSet, basename='compliance-dossier')
router.register('api-clients', integrations.ApiClientViewSet, basename='api-client')

urlpatterns = [
    # Réseau de distribution et comptes (voir views/network.py)
    path('home/', home.HomeView.as_view(), name='home'),
    path('performance/kpis/', performance.KpiView.as_view(), name='performance-kpis'),
    path('performance/reports/', performance.PerformanceReportView.as_view(), name='performance-reports'),
    path('performance/targets/', performance.TargetListView.as_view(), name='performance-targets'),
    path('performance/targets/<int:pk>/', performance.TargetDetailView.as_view(), name='performance-target'),
    path('performance/options/', performance.OptionsView.as_view(), name='performance-options'),
    path('performance/report/', performance.ReportView.as_view(), name='performance-report'),
    path('performance/commissions/', performance.CommissionView.as_view(), name='performance-commissions'),
    path('performance/campaigns/<int:pk>/roi/', performance.CampaignRoiView.as_view(), name='performance-campaign-roi'),
    path('performance/products/', products.ProductListView.as_view(), name='performance-products'),
    path('performance/products/<int:pk>/', products.ProductDetailView.as_view(), name='performance-product'),
    path('performance/stock-cover/', products.StockCoverView.as_view(), name='performance-stock-cover'),
    path('pricing/promotions/<int:pk>/effect/', products.PromotionEffectView.as_view(), name='pricing-promotion-effect'),
    path('stock-lots/', products.StockLotListView.as_view(), name='stock-lots'),
    path('stock-lots/<int:pk>/', products.StockLotDetailView.as_view(), name='stock-lot'),
    path('stock-lots/<int:pk>/trace/', products.StockLotTraceView.as_view(), name='stock-lot-trace'),
    path('pricing/promotions/', sales.PromotionListView.as_view(), name='pricing-promotions'),
    path('pricing/promotions/<int:pk>/', sales.PromotionDetailView.as_view(), name='pricing-promotion'),
    path('pricing/tiers/', sales.PriceTierView.as_view(), name='pricing-tiers'),
    path('returns/', sales.ReturnListView.as_view(), name='returns'),
    path('returns/<int:pk>/<str:action>/', sales.ReturnDecisionView.as_view(), name='return-decision'),
    # Opérations du dépôt et du terrain (voir views/operations.py)
    path('invoices/', operations.InvoiceListView.as_view(), name='invoices'),
    path('invoices/issue/', operations.InvoiceIssueView.as_view(), name='invoice-issue'),
    path('invoices/<int:pk>/', operations.InvoiceDetailView.as_view(), name='invoice'),
    path('billing/profile/', operations.BillingProfileView.as_view(), name='billing-profile'),
    path('accounting/export/', operations.AccountingExportView.as_view(), name='accounting-export'),
    path('deliveries/runs/', operations.DeliveryRunListView.as_view(), name='delivery-runs'),
    path('deliveries/runs/<int:pk>/', operations.DeliveryRunDetailView.as_view(), name='delivery-run'),
    path('deliveries/runs/<int:pk>/start/', operations.DeliveryRunStartView.as_view(), name='delivery-run-start'),
    path('deliveries/options/', operations.DeliveryOptionsView.as_view(), name='delivery-options'),
    path('fleet/vehicles/', fleet.VehicleListView.as_view(), name='fleet-vehicles'),
    path('fleet/vehicles/<int:pk>/', fleet.VehicleDetailView.as_view(), name='fleet-vehicle'),
    path('fleet/check/', fleet.FleetCheckView.as_view(), name='fleet-check'),
    path('fleet/defaults/', fleet.FleetDefaultsView.as_view(), name='fleet-defaults'),
    path('deliveries/stops/<int:pk>/<str:action>/', operations.DeliveryStopActionView.as_view(), name='delivery-stop'),
    path('mobile-vendor/deliveries/', operations.VendorDeliveriesView.as_view(), name='vendor-deliveries'),
    path('mobile-vendor/deliveries/stops/<int:pk>/<str:action>/', operations.VendorStopActionView.as_view(), name='vendor-delivery-stop'),
    path('mobile-vendor/cash/', operations.VendorCashView.as_view(), name='vendor-cash'),
    path('cash/pending/', operations.CashPendingView.as_view(), name='cash-pending'),
    path('cash/pending/<int:vendor>/', operations.CashPendingView.as_view(), name='cash-pending-vendor'),
    path('cash/handovers/', operations.CashHandoverView.as_view(), name='cash-handovers'),
    path('stock-counts/', operations.StockCountListView.as_view(), name='stock-counts'),
    path('stock-counts/<int:pk>/', operations.StockCountDetailView.as_view(), name='stock-count'),
    path('stock-counts/<int:pk>/<str:action>/', operations.StockCountActionView.as_view(), name='stock-count-action'),
    path('supplier-orders/', operations.SupplierOrderListView.as_view(), name='supplier-orders'),
    path('supplier-orders/options/', operations.SupplierOrderOptionsView.as_view(), name='supplier-order-options'),
    path('supplier-orders/<int:pk>/', operations.SupplierOrderDetailView.as_view(), name='supplier-order'),
    path('supplier-orders/<int:pk>/<str:action>/', operations.SupplierOrderActionView.as_view(), name='supplier-order-action'),
    path('push/devices/', operations.PushDeviceView.as_view(), name='push-devices'),
    path('competition/observations/', operations.CompetitorObservationView.as_view(), name='competition-observations'),
    path('competition/summary/', operations.CompetitionSummaryView.as_view(), name='competition-summary'),
    path('mobile-vendor/shops/', mobile.VendorShopsView.as_view(), name='vendor-shops'),
    path('mobile-vendor/shops/<int:pk>/', mobile.VendorShopDetailView.as_view(), name='vendor-shop'),
    path('mobile-vendor/performance/', mobile.VendorPerformanceView.as_view(), name='vendor-performance'),
    path('mobile-vendor/orders/<int:pk>/payment/', mobile.VendorPaymentView.as_view(), name='vendor-payment'),
    path('mobile-vendor/orders/<int:pk>/history/', mobile.VendorOrderHistoryView.as_view(), name='vendor-order-history'),
    path('mobile-vendor/van/', mobile.VendorVanView.as_view(), name='vendor-van'),
    path('mobile-vendor/catalog/', mobile.VendorCatalogView.as_view(), name='vendor-catalog'),
    path('mobile-vendor/orders/', mobile.VendorOrdersView.as_view(), name='vendor-orders'),
    path('auth/signup/request/', mobile.SignupRequestView.as_view(), name='signup-request'),
    path('auth/signup/verify/', mobile.SignupVerifyView.as_view(), name='signup-verify'),
    path('network/overview/', network.NetworkOverviewView.as_view(), name='network-overview'),
    path('network/ranking/', network.DistributorRankingView.as_view(), name='network-ranking'),
    path('network/distributors/<int:pk>/', network.DistributorDetailView.as_view(), name='network-distributor'),
    path('network/photos/', network.DistributorPhotosView.as_view(), name='network-photos'),
    path('network/transfers/', network.TransferListView.as_view(), name='network-transfers'),
    path('network/transfers/stock/', network.TransferStockView.as_view(), name='network-transfer-stock'),
    path('network/transfers/proposals/', network.TransferProposalView.as_view(), name='network-transfer-proposals'),
    path('network/transfers/<int:pk>/<str:action>/', network.TransferActionView.as_view(), name='network-transfer-action'),
    path('network/field-sales/', network.FieldSalesView.as_view(), name='network-field-sales'),
    path('network/commercials/', commercials.CommercialListView.as_view(), name='commercials'),
    path('network/commercials/vans/', commercials.VanListView.as_view(), name='vans'),
    path('network/commercials/vans/load/', commercials.VanLoadView.as_view(), name='van-load'),
    path('network/commercials/vans/<int:pk>/close/', commercials.VanCloseView.as_view(), name='van-close'),
    path('network/commercials/<int:pk>/', commercials.CommercialDetailView.as_view(), name='commercial-detail'),
    path('network/commercials/<int:pk>/distributors/', commercials.CommercialDistributorsView.as_view(), name='commercial-distributors'),
    path('network/commercials/<int:pk>/<str:action>/', commercials.CommercialToggleView.as_view(), name='commercial-toggle'),
    path('network/stock/', orders.PointStockView.as_view(), name='network-stock'),
    path('orders/partners/', orders.OrderPartnersView.as_view(), name='order-partners'),
    path('orders/catalog/', orders.OrderCatalogView.as_view(), name='order-catalog'),
    path('orders/place/', orders.OrderPlaceView.as_view(), name='order-place'),
    path('orders/<int:pk>/status/', orders.OrderStatusView.as_view(), name='order-status'),
    path('orders/<int:pk>/history/', orders.OrderHistoryView.as_view(), name='order-history'),
    path('orders/<int:pk>/approve/', orders.OrderApproveView.as_view(), name='order-approve'),
    path('orders/<int:pk>/backorder/', orders.OrderBackorderView.as_view(), name='order-backorder'),
    path('orders/<int:pk>/assign/', orders.OrderAssignView.as_view(), name='order-assign'),
    path('orders/policy/', orders.OrderPolicyView.as_view(), name='order-policy'),
    path('orders/schedules/', orders.OrderScheduleListView.as_view(), name='order-schedules'),
    path('orders/schedules/<int:pk>/', orders.OrderScheduleDetailView.as_view(), name='order-schedule'),
    path('orders/cancel-reasons/', orders.CancelReasonsView.as_view(), name='order-cancel-reasons'),
    path('boutique/stock/', merchant.ShopStockView.as_view(), name='shop-stock'),
    path('boutique/stock/sale/', merchant.ShopStockView.as_view(), name='shop-stock-sale'),
    path('accounts/', network.AccountListView.as_view(), name='accounts'),
    path('accounts/options/', network.AccountOptionsView.as_view(), name='accounts-options'),
    path('accounts/events/', network.AccessEventListView.as_view(), name='accounts-events'),
    path('accounts/<int:pk>/', network.AccountDetailView.as_view(), name='account-detail'),
    path('accounts/<int:pk>/password/', network.AccountPasswordView.as_view(), name='account-password'),
    path('audit/field-config/', audit.FieldConfigView.as_view(), name='audit-field-config'),
    path('audit/review/', audit.VisitReviewView.as_view(), name='audit-review'),
    path('audit/review/<int:pk>/', audit.VisitReviewView.as_view(), name='audit-review-decision'),
    path('availability/report/', commercial.AvailabilityReportView.as_view(), name='availability-report'),
    path('white-space/', field.WhiteSpaceView.as_view(), name='white-space'),
    path('intelligence/health/', intelligence.GraphHealthView.as_view(), name='graph-health'),
    path('intelligence/agents/', intelligence.AgentsView.as_view(), name='agents'),
    path('intelligence/pilotage/', intelligence.PilotageView.as_view(), name='pilotage'),
    path('intelligence/ia/', intelligence.AiRecommendationsView.as_view(), name='ai-recommendations'),
    path('intelligence/ia/analyser/', intelligence.AiAnalyzeView.as_view(), name='ai-analyze'),
    path('intelligence/ia/<int:pk>/decision/', intelligence.AiDecisionView.as_view(), name='ai-decision'),
    path('payments/webhook/<str:provider>/', finance.PaymentWebhookView.as_view(), name='payment-webhook'),
    # Commande / statut / catalogue par SMS ou WhatsApp
    path('messages/webhook/<str:provider>/', messaging.MessageWebhookView.as_view(), name='message-webhook'),
    # App commerçant (BoutiqueApp)
    path('boutique/me/', merchant.ShopView.as_view(), name='shop-me'),
    path('boutique/suppliers/', merchant.SuppliersView.as_view(), name='shop-suppliers'),
    path('boutique/catalog/', merchant.CatalogView.as_view(), name='shop-catalog'),
    path('boutique/orders/', merchant.ShopOrdersView.as_view(), name='shop-orders'),
    path('boutique/order-options/', merchant.ShopOrderOptionsView.as_view(), name='shop-order-options'),
    path('boutique/orders/<int:order_id>/history/', merchant.ShopOrderHistoryView.as_view(), name='shop-order-history'),
    path('boutique/orders/<int:order_id>/<str:action>/', merchant.ShopOrderActionView.as_view(), name='shop-order-action'),
    path('boutique/restock/', merchant.ShopRestockView.as_view(), name='shop-restock'),
    path('boutique/financing/', merchant.ShopFinancingView.as_view(), name='shop-financing'),
    path('boutique/credit/', merchant.ShopCreditView.as_view(), name='shop-credit'),
    path('boutique/credit/request/', merchant.ShopCreditRequestView.as_view(), name='shop-credit-request'),
    path('boutique/credit/repay/', merchant.ShopCreditRepayView.as_view(), name='shop-credit-repay'),
    path('boutique/credit/repayments/<str:reference>/', merchant.ShopCreditRepaymentStatusView.as_view(),
         name='shop-credit-repayment'),
    path('boutique/consent/', merchant.ShopConsentView.as_view(), name='shop-consent'),
    path('boutique/payments/<str:reference>/', merchant.ShopPaymentStatusView.as_view(), name='shop-payment'),
    # API partenaires (clé API)
    path('partner/v1/merchants/', integrations.PartnerMerchantsView.as_view(), name='partner-merchants'),
    path('partner/v1/merchants/<str:merchant_id>/', integrations.PartnerMerchantDetailView.as_view(),
         name='partner-merchant-detail'),
    path('partner/v1/financing/dossiers/', integrations.PartnerFinancingListView.as_view(), name='partner-financing'),
    path('partner/v1/financing/dossiers/<int:pk>/', integrations.PartnerFinancingDetailView.as_view(),
         name='partner-financing-detail'),
    path('partner/v1/financing/dossiers/<int:pk>/decision/', integrations.PartnerFinancingDecisionView.as_view(),
         name='partner-financing-decision'),
    path('partner/v1/financing/dossiers/<int:pk>/disbursement/',
         integrations.PartnerFinancingDisbursementView.as_view(), name='partner-financing-disbursement'),
    path('partner/v1/financing/dossiers/<int:pk>/repayments/', integrations.PartnerFinancingRepaymentView.as_view(),
         name='partner-financing-repayment'),
    path('partner/v1/financing/dossiers/<int:pk>/incident/', integrations.PartnerFinancingIncidentView.as_view(),
         name='partner-financing-incident'),
    path('', include(router.urls)),
]
