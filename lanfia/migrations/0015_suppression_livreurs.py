"""Le référentiel des livreurs disparaît : ils sont devenus vendeurs-livreurs (migration 0014)."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [('lanfia', '0014_vendeurs_livreurs')]
    operations = [
        migrations.RemoveField(model_name='deliveryrun', name='courier'),
        migrations.RemoveField(model_name='vehicle', name='courier'),
        migrations.DeleteModel(name='Courier'),
    ]
