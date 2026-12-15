from django.urls import path, register_converter
from . import views
from .converters import EncryptedDisposisiIdConverter
from django.conf import settings
from django.conf.urls.static import static

app_name = 'disposisi'

register_converter(EncryptedDisposisiIdConverter, 'disposisi_id')

urlpatterns = [
    path('', views.list_disposisi, name='disposisi'),
    path('export/archive/', views.export_disposisi_archive, name='export_archive'),
    path('excel/delete/', views.delete_excel_imports, name='delete_excel_imports'),
    path(
        'agenda/refresh/',
        views.refresh_agenda_numbers,
        name='refresh_agenda_numbers',
    ),
    path('tambah/', views.tambah_disposisi, name='tambahdisposisi'),
    path('<disposisi_id:pk>/', views.detail_disposisi, name='detaildisposisi'),
    path('edit/<disposisi_id:pk>/', views.update_disposisi, name='editdisposisi'),
    path('document/upload/<disposisi_id:pk>/', views.upload_letter_document, name='upload_letter_document'),
    path('<disposisi_id:pk>/signature/request/', views.request_letter_signature, name='request_letter_signature'),
    path('<disposisi_id:pk>/signature/return/', views.return_signed_letter, name='return_signed_letter'),
    path('<disposisi_id:pk>/signature/page/<int:page>/', views.letter_signature_page, name='letter_signature_page'),
    path('<disposisi_id:pk>/signature/receive/', views.receive_signed_letter, name='receive_signed_letter'),
    path('hapus/<disposisi_id:pk>/', views.hapus_disposisi, name='hapusdisposisi'),
    path('preview/<disposisi_id:pk>/', views.preview_disposisi, name='previewdisposisi'),
    path('preview/<disposisi_id:pk>/pdf/', views.download_disposisi_pdf, name='disposisi_pdf'),
    path(
        '<disposisi_id:pk>/document/combined/',
        views.combined_director_document,
        name='combined_director_document',
    ),
    path(
        '<disposisi_id:pk>/document/disposisi/preview/',
        views.preview_uploaded_disposisi,
        name='preview_uploaded_disposisi',
    ),
    path(
        '<disposisi_id:pk>/document/disposisi/view/',
        views.view_uploaded_disposisi,
        name='view_uploaded_disposisi',
    ),
    path(
        '<disposisi_id:pk>/document/disposisi/download/',
        views.download_uploaded_disposisi,
        name='download_uploaded_disposisi',
    ),
    path(
        '<disposisi_id:pk>/document/<str:kind>/preview/',
        views.preview_document,
        name='preview_document',
    ),
    path(
        '<disposisi_id:pk>/document/<str:kind>/view/',
        views.view_document,
        name='view_document',
    ),
    path(
        '<disposisi_id:pk>/document/<str:kind>/',
        views.download_document,
        name='download_document',
    ),
    path('<disposisi_id:pk>/upload/', views.upload_disposisi, name='uploaddisposisi'),
    path(
        '<disposisi_id:pk>/upload/offline/review/',
        views.review_offline_disposisi,
        name='reviewoffline',
    ),
    path(
        '<disposisi_id:pk>/upload/offline/',
        views.upload_offline_disposisi,
        name='uploadoffline',
    ),
    path(
        '<disposisi_id:pk>/upload/offline/file/',
        views.upload_offline_file,
        name='upload_offline_file',
    ),
    path('<disposisi_id:pk>/online/cancel/', views.cancel_online_disposisi, name='cancelonline'),
    path('<disposisi_id:pk>/online/decision/', views.decide_online_disposisi, name='decisiononline'),
    path(
        '<disposisi_id:pk>/online/review-dirut/',
        views.review_dirut_disposisi,
        name='reviewdirut',
    ),
    path('<disposisi_id:pk>/online/return-dirut/', views.return_dirut_disposisi, name='returndirut'),
    path('<disposisi_id:pk>/online/isi/', views.isi_online_disposisi, name='isionline'),
    path('<disposisi_id:pk>/online/share/', views.share_online_disposisi, name='shareonline'),
    path('<disposisi_id:pk>/online/receive/', views.receive_shared_disposisi, name='receiveonline'),
    path('<disposisi_id:pk>/online/complete/', views.complete_shared_disposisi, name='completeonline'),
    path('<disposisi_id:pk>/online/final-approve/', views.approve_completed_disposisi, name='approvecomplete'),
    path('<disposisi_id:pk>/online/final-cancel/', views.cancel_completed_disposisi, name='cancelcomplete'),
    path('<disposisi_id:pk>/previous-step/', views.return_to_previous_disposisi_step, name='previous_step'),
]
