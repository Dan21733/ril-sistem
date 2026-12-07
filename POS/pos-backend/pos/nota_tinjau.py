"""Menahan nota final tablet yang tidak lolos pemeriksaan server (NotaTinjau).

Tablet mengirim `final_lokal: true` untuk nota yang PIN-nya sudah cocok di
tablet dan sudah final (dicetak, diserahkan ke pembeli). Nota seperti itu
tidak bisa "diperbaiki" kasir lagi, jadi penolakan server hanya membuat nota
nyangkut di tablet dan memblokir penjualan berikutnya. Sebagai gantinya nota
ditahan di sini, tablet diberi jawaban "terkirim", dan pemilik memutuskan dari
master.

Yang TIDAK ditahan: konflik identitas nota (409) dan pembatasan percobaan PIN
(429); keduanya tetap dijawab seperti biasa.
"""
import uuid

from django.db.models import Q

from .models import NotaTinjau

PESAN_DITAHAN = "Nota diterima server dan menunggu ACC pemilik"


def sync_id_dari(data):
    try:
        return uuid.UUID(str((data or {}).get("sync_id")))
    except (TypeError, ValueError, AttributeError):
        return None


def sudah_ditahan(sync_id):
    if sync_id is None:
        return None
    return NotaTinjau.objects.filter(sync_id=sync_id).first()


def _bersihkan(data):
    """Salinan payload untuk disimpan: tanpa PIN, aman untuk JSON."""
    import json

    bersih = {k: v for k, v in dict(data or {}).items() if k not in ("pin", "final_lokal")}
    return json.loads(json.dumps(bersih, default=str))


def tahan(data, alasan, device_code=None, worker_id=None):
    """Simpan nota. Kembalikan baris NotaTinjau, atau None kalau sync_id tidak sah."""
    sync_id = sync_id_dari(data)
    if sync_id is None:
        return None
    nota, _ = NotaTinjau.objects.get_or_create(
        sync_id=sync_id,
        defaults={
            "transaction_id": (data or {}).get("transaction_id") or None,
            "device_code": device_code or "",
            "payload": _bersihkan(data),
            "worker_id": worker_id,
            "alasan": str(alasan).replace("pin: ", "PIN: ", 1)[:2000],
        },
    )
    return nota


def jawaban(nota):
    """Bentuk jawaban yang dianggap tablet sebagai nota terkirim."""
    return {
        "status": "new",
        "sync_id": str(nota.sync_id),
        "transaction_id": nota.transaction_id,
        "ditahan": True,
        "detail": f"{PESAN_DITAHAN}: {nota.alasan}",
    }


def _angka(nilai):
    try:
        return int(nilai)
    except (TypeError, ValueError):
        return 0


def baris_riwayat(device_code, on_date=None, scope="self", worker_id=None, batas=100):
    """Nota yang ditahan (menunggu ACC / ditolak) sebagai baris riwayat kasir.

    Nota ditahan tidak ada di tabel transactions sampai pemilik menerimanya,
    jadi tanpa ini nota yang sudah dicetak tablet hilang dari riwayat (laporan
    pemilik 7 Des 2026). Nota yang sudah diterima tidak ikut: ia sudah tampil
    sebagai nota biasa.
    """
    import datetime

    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    from .models import Worker

    qs = NotaTinjau.objects.exclude(status="diterima")
    if scope == "self":
        qs = qs.filter(Q(device_code=device_code) | Q(transaction_id__startswith=f"{device_code}-"))
    elif scope == "akun":
        qs = qs.filter(worker_id=worker_id)
    zona = timezone.get_current_timezone()
    nama = {}
    hasil = []
    for nota in qs.order_by("-masuk")[:500]:
        data = nota.payload if isinstance(nota.payload, dict) else {}
        waktu = parse_datetime(str(data.get("transaction_time") or "")) or nota.masuk
        if timezone.is_naive(waktu):
            waktu = timezone.make_aware(waktu, zona)
        if on_date is not None and timezone.localtime(waktu, zona).date() != on_date:
            continue
        items = []
        for b in data.get("items") or []:
            if not isinstance(b, dict):
                continue
            qty, harga = _angka(b.get("quantity")), _angka(b.get("unit_price"))
            items.append({
                "item_name": str(b.get("item_name") or ""), "variant": str(b.get("variant") or ""),
                "quantity": qty, "unit_price": harga, "discount": _angka(b.get("discount")),
                "subtotal": _angka(b.get("subtotal")) or qty * harga,
            })
        if nota.worker_id and nota.worker_id not in nama:
            nama[nota.worker_id] = Worker.objects.filter(id=nota.worker_id).values_list("name", flat=True).first()
        hasil.append({
            "sync_id": str(nota.sync_id),
            "transaction_id": nota.transaction_id,
            "transaction_time": waktu.isoformat(),
            "cust_name": data.get("cust_name"),
            "phone_no": data.get("phone_no"),
            "item_amount": _angka(data.get("item_amount")) or sum(b["subtotal"] for b in items),
            "shipping_amount": _angka(data.get("shipping_amount")),
            "total_amount": _angka(data.get("total_amount")),
            "payment_method": str(data.get("payment_method") or ""),
            "payment_amount": _angka(data.get("payment_amount")),
            "change_amount": _angka(data.get("change_amount")),
            "worker_name": nama.get(nota.worker_id) or "",
            "device_code": nota.device_code or None,
            "tinjau": nota.status,
            "alasan": nota.catatan if nota.status == "ditolak" and nota.catatan else nota.alasan,
            "items": items,
        })
        if len(hasil) >= batas:
            break
    hasil.sort(key=lambda r: r["transaction_time"], reverse=True)
    return hasil
