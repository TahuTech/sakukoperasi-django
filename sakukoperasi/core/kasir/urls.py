from django.urls import path

from . import views

app_name = 'kasir'

urlpatterns = [
    path('', views.beranda, name='beranda'),
    path('masuk/', views.Masuk.as_view(), name='masuk'),
    path('keluar/', views.Keluar.as_view(), name='keluar'),
    path('cari/', views.cari, name='cari'),
    path('tunggakan/', views.tunggakan, name='tunggakan'),
    path('anggota/<int:pk>/', views.anggota, name='anggota'),
    path('anggota/<int:pk>/angsuran/', views.angsuran, name='angsuran'),
    path('anggota/<int:pk>/denda/', views.denda, name='denda'),
    path('anggota/<int:pk>/setor/', views.setor, name='setor'),
    path('anggota/<int:pk>/tarik/', views.tarik, name='tarik'),
    path('anggota/<int:pk>/pinjaman/', views.pinjaman, name='pinjaman'),
]
