"""
Donne une image à chaque produit qui n'en a pas (produits importés ou créés avant que l'image soit obligatoire) :
visuel 512 px aux couleurs du produit, avec ses initiales et son nom. À remplacer par la vraie photo dès que possible
(Stock & produits › Produits › Modifier). Les produits reçus par transfert ou commande gardent l'image de leur origine.

Usage : python manage.py generate_product_images [--dry-run]
"""
import hashlib
import textwrap
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand

from api.models import Product

PALETTE = ['#0B5FB8', '#0A9E7A', '#D08A00', '#2E4DB0', '#B03318', '#0E8C8C', '#8E44AD', '#C0392B', '#16A085', '#2C3E50']


def initials(name):
    words = [w for w in name.replace('(', ' ').split() if w[:1].isalnum()]
    return ''.join(w[0] for w in words[:2]).upper() or '?'


def font(size, bold=True):
    from PIL import ImageFont
    for path in ('/System/Library/Fonts/Supplemental/Arial Bold.ttf' if bold else '/System/Library/Fonts/Supplemental/Arial.ttf',
                 '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf' if bold else '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render(name, size=512):
    from PIL import Image, ImageDraw
    color = PALETTE[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(PALETTE)]
    img = Image.new('RGB', (size, size), color)
    draw = ImageDraw.Draw(img)
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    lighter = tuple(min(255, c + 28) for c in (r, g, b))
    draw.ellipse((size * 0.62, -size * 0.30, size * 1.30, size * 0.38), fill=lighter)
    draw.rounded_rectangle((size * 0.08, size * 0.08, size * 0.92, size * 0.92), radius=size * 0.08,
                           outline=(255, 255, 255), width=max(2, size // 128))
    big = font(int(size * 0.30))
    text = initials(name)
    box = draw.textbbox((0, 0), text, font=big)
    draw.text(((size - (box[2] - box[0])) / 2, size * 0.24), text, font=big, fill='white')
    small = font(int(size * 0.075))
    lines = textwrap.wrap(name, width=20)[:3]
    y = size * 0.62
    for line in lines:
        box = draw.textbbox((0, 0), line, font=small)
        draw.text(((size - (box[2] - box[0])) / 2, y), line, font=small, fill='white')
        y += size * 0.095
    out = BytesIO()
    img.save(out, 'PNG', optimize=True)
    return out.getvalue()


class Command(BaseCommand):
    help = "Crée une image (initiales + nom) pour chaque produit sans image."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--refresh', action='store_true', help="Refait aussi les images déjà générées.")

    def handle(self, *args, dry_run=False, refresh=False, **options):
        from django.core.files.storage import default_storage
        from api.product_images import _known, product_image, thumbnail_name
        done = 0
        for product in Product.objects.prefetch_related('variants', 'images').order_by('id'):
            generated = (product.main_image.name or '').startswith('products/generated/')
            if refresh and generated and not dry_run:
                for name in (thumbnail_name(product.main_image.name), product.main_image.name):
                    if default_storage.exists(name):
                        default_storage.delete(name)
                _known.pop(product.main_image.name, None)
                product.main_image = None
            elif product_image(product):
                continue  # a déjà une image (la sienne, celle d'une variante ou de son origine)
            done += 1
            if not dry_run:
                product.main_image.save(f"generated/{product.sku or product.pk}.png", ContentFile(render(product.name)), save=False)
                Product.objects.filter(pk=product.pk).update(main_image=product.main_image.name)
        self.stdout.write(self.style.SUCCESS(f"{done} produit(s) {'sans image' if dry_run else 'illustré(s)'}."))
