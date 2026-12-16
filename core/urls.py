from django.urls import path
from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("menu/", views.menu, name="menu"),
    path("notes/", views.notes, name="notes"),
    path("quiz/", views.quiz, name="quiz"),
    path("worksheet/", views.worksheet, name="worksheet"),
    path("concepts/", views.concepts, name="concepts"),
    path("study/", views.study, name="study"),
    path("study/part/", views.study_part, name="study_part"),
    path("papers/", views.papers, name="papers"),
    path("papers/part/", views.papers_part, name="papers_part"),
    path("qpaper/", views.qpaper_start, name="qpaper_start"),
    path("qpaper/make/", views.qpaper_make, name="qpaper_make"),
    path("qpaper/part/", views.qpaper_part, name="qpaper_part"),
    path("chat/", views.chat, name="chat"),
    path("chat/send/", views.chat_send, name="chat_send"),
    path("chat/reset/", views.chat_reset, name="chat_reset"),
]
