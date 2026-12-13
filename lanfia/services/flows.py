"""
Flux commerciaux d'un point de vente. Une commande a un vendeur (Order.point_of_sale, souvent un
distributeur) et un acheteur (Order.buyer_pos, la boutique). Les indicateurs d'une boutique
(score, réassort, passeport) portent sur les commandes où elle est l'une ou l'autre.
"""
from django.db.models import Q

from api.models import Order


def orders_of(pos):
    return Order.objects.filter(Q(buyer_pos=pos) | Q(point_of_sale=pos))


def orders_of_many(outlets):
    return Order.objects.filter(Q(buyer_pos__in=outlets) | Q(point_of_sale__in=outlets)).distinct()


def merchant_of(order):
    """Le marchand dont le flux est enrichi par la commande : l'acheteur s'il est connu."""
    return order.buyer_pos or order.point_of_sale
