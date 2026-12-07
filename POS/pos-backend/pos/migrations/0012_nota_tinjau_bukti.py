from django.db import migrations, models


class Migration(migrations.Migration):
    """Bukti transfer nota yang ditahan (7 Des 2026).

    Tabel `payment_proof` mewajibkan notanya ada di `transactions`, sedangkan nota
    ditahan baru masuk ke sana setelah ACC pemilik. Bukti yang tiba lebih dulu
    dicatat di sini dan dipindahkan ke `payment_proof` saat nota diterima.
    """

    dependencies = [("pos", "0011_kas_cek")]

    operations = [
        migrations.AddField(
            model_name="notatinjau",
            name="bukti",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
