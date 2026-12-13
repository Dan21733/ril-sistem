from django.db import migrations, models
import django.db.models.deletion


def isi_lama(apps, schema_editor):
    """Faktur yang dulu dipisah hanya tercatat di catatan "Dipisah dari PO-...": sambungkan ke pesanannya."""
    Pembelian = apps.get_model("master", "Pembelian")
    for po in Pembelian.objects.filter(catatan__startswith="Dipisah dari ", pesanan_asal__isnull=True):
        nomor = po.catatan[len("Dipisah dari "):].split(" ")[0].rstrip(".,")
        asal = Pembelian.objects.filter(nomor=nomor).exclude(pk=po.pk).first()
        if asal:
            po.pesanan_asal = asal
            po.save(update_fields=["pesanan_asal"])


class Migration(migrations.Migration):
    dependencies = [("master", "0073_pengirim")]
    operations = [
        migrations.AddField(
            model_name="pembelian", name="pesanan_asal",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="pecahan", to="master.pembelian"),
        ),
        migrations.RunPython(isi_lama, migrations.RunPython.noop),
    ]
