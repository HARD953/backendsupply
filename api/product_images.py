"""
Image d'un produit partout où il est cité, sans alourdir les écrans : une vignette de 256 px (JPEG ~15 Ko, nette jusqu'à ~128 px affichés sur écran haute définition),
fabriquée une fois à partir de l'image d'origine puis servie depuis /media/thumbs/.

Image retenue pour une variante : la sienne, sinon celle de son produit, sinon (stock reçu par transfert ou
commande) celle de la variante d'origine chez le fournisseur.
"""
import os
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

THUMB_SIZE = 256
_known = {}  # nom d'origine → nom de la vignette (évite de reconsulter le disque)


def thumbnail_name(name, size=THUMB_SIZE):
    base, _ = os.path.splitext(name)
    return f"thumbs/{size}/{base}.jpg"


def make_thumbnail(field, size=THUMB_SIZE):
    """Chemin de la vignette (créée au besoin), ou None si l'image manque ou est illisible."""
    if not field or not getattr(field, 'name', None):
        return None
    name = field.name
    if name in _known:
        return _known[name]
    target = thumbnail_name(name, size)
    if not default_storage.exists(target):
        try:
            from PIL import Image, ImageOps
            with default_storage.open(name, 'rb') as src:
                img = ImageOps.exif_transpose(Image.open(src))
                img.thumbnail((size, size))
                if img.mode not in ('RGB', 'L'):
                    background = Image.new('RGB', img.size, (255, 255, 255))
                    background.paste(img, mask=img.split()[-1] if img.mode in ('RGBA', 'LA') else None)
                    img = background
                out = BytesIO()
                img.convert('RGB').save(out, 'JPEG', quality=72, optimize=True, progressive=True)
            default_storage.save(target, ContentFile(out.getvalue()))
        except Exception:
            return None
    _known[name] = target
    return target


def variant_image(variant, depth=0):
    """Image d'origine d'une variante (champ image), en remontant produit puis variante source."""
    if variant is None or depth > 4:
        return None
    if variant.image:
        return variant.image
    product = variant.product
    if product.main_image:
        return product.main_image
    gallery = product.images.first() if hasattr(product, 'images') else None
    if gallery and gallery.image:
        return gallery.image
    return variant_image(variant.source_variant, depth + 1) if variant.source_variant_id else None


def product_image(product):
    if product.main_image:
        return product.main_image
    for variant in product.variants.all():
        image = variant_image(variant)
        if image:
            return image
    gallery = product.images.first()
    return gallery.image if gallery else None


def url_for(path, request=None):
    if not path:
        return None
    url = default_storage.url(path)
    return request.build_absolute_uri(url) if request is not None else url


def variant_thumb(variant, request=None):
    return url_for(make_thumbnail(variant_image(variant)), request)


def product_thumb(product, request=None):
    return url_for(make_thumbnail(product_image(product)), request)


def point_of_sale_image(pos):
    """Image d'un point de vente / distributeur : sa photo de profil, sinon sa première photo (façade d'abord)."""
    if pos.avatar:
        return pos.avatar
    photo = sorted(pos.photos.all(), key=lambda p: (p.type != 'facade', p.order, p.created_at))[:1]
    return photo[0].image if photo else None


def point_of_sale_thumb(pos, request=None):
    return url_for(make_thumbnail(point_of_sale_image(pos)), request)


def absolutize(rows, request, key='thumbnail'):
    """Rend absolues les adresses de vignettes de lignes construites sans requête (services)."""
    for row in rows:
        if row.get(key) and request is not None and row[key].startswith('/'):
            row[key] = request.build_absolute_uri(row[key])
    return rows
