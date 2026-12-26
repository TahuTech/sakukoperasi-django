// Pelengkap tampilan kasir. Semua alur tetap jalan tanpa JavaScript; validasi ada di server.
(function () {
  'use strict';

  const rupiah = (value) => 'Rp ' + Math.round(value).toLocaleString('id-ID');
  const toNumber = (text) => Number(text.replace(/[.\s]|Rp/g, '').replace(',', '.'));
  const toField = (value) => value.toLocaleString('id-ID', { maximumFractionDigits: 2 });

  // Pencarian langsung saat mengetik.
  const search = document.querySelector('[data-cari]');
  if (search) {
    const results = document.getElementById('hasil');
    let timer;
    let latest = 0;
    search.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const current = ++latest;
        const response = await fetch(search.dataset.cari + '?q=' + encodeURIComponent(search.value));
        // Sesi habis dialihkan ke halaman login; jangan sisipkan halaman itu ke hasil.
        if (response.redirected) { location.reload(); return; }
        const html = await response.text();
        if (response.ok && current === latest) results.innerHTML = html;
      }, 200);
    });
  }

  // Nominal: isi otomatis sesuai pilihan, pemisah ribuan, dan sisa setelah bayar.
  const amount = document.querySelector('[data-nominal]');
  if (amount) {
    const form = amount.form;
    const selected = () => form.querySelector('input[type=radio]:checked');
    const payAll = form.querySelector('[data-lunasi]');
    const after = form.querySelector('[data-sisa-setelah]');

    const update = () => {
      const choice = selected();
      if (!after || !choice || !choice.dataset.sisa) return;
      const rest = Number(choice.dataset.sisa) - (toNumber(amount.value) || 0);
      after.hidden = false;
      after.querySelector('strong').textContent = rest < 0 ? 'melebihi sisa' : rupiah(rest);
      after.classList.toggle('merah', rest < 0);
    };

    amount.addEventListener('input', () => {
      const digits = amount.value.replace(/\D/g, '');
      // Nominal dengan sen (koma) dibiarkan apa adanya.
      if (!amount.value.includes(',')) amount.value = digits ? toField(Number(digits)) : '';
      update();
    });
    form.addEventListener('change', (event) => {
      if (event.target.type !== 'radio') return;
      const value = event.target.dataset.angsuran;
      if (value !== undefined) amount.value = Number(value) ? toField(Number(value)) : '';
      update();
    });
    if (payAll) {
      payAll.hidden = false;
      payAll.addEventListener('click', () => {
        const choice = selected();
        if (!choice) return;
        amount.value = toField(Number(choice.dataset.sisa));
        update();
      });
    }
    update();
  }

  // Tombol cetak hanya berguna dengan JavaScript; tanpa itu, cetak lewat menu browser.
  const print = document.querySelector('[data-cetak]');
  if (print) {
    print.hidden = false;
    print.addEventListener('click', () => window.print());
  }

  // Cegah klik ganda pada tombol simpan. Server juga menolak token yang sudah dipakai.
  document.querySelectorAll('form[data-sekali]').forEach((form) => {
    let sent = false;
    form.addEventListener('submit', (event) => {
      if (sent) { event.preventDefault(); return; }
      sent = true;
      // Ditunda agar nilai tombol yang ditekan tetap ikut terkirim.
      setTimeout(() => form.querySelectorAll('button').forEach((button) => { button.disabled = true; }), 0);
    });
  });
  // Kembali lewat tombol Back: halaman dari cache browser harus bisa dipakai lagi.
  window.addEventListener('pageshow', (event) => { if (event.persisted) location.reload(); });
})();
