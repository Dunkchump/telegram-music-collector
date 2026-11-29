import json
import os
from pathlib import Path
import streamlit as st
import pandas as pd
from dotenv import load_dotenv
load_dotenv()
from tmc.db import Database
from tmc.extract import extract_from_export
from tmc.importer import import_data
from tmc.intelligence import (
    analyze_links,
    AUTO_ADD_CONFIDENCE,
    youtube_recheck_candidates,
    youtube_manual_review_candidates,
    youtube_manual_approval_candidates,
)
from tmc.youtube_sync import (
    YouTubeSyncError,
    connect_youtube,
    disconnect_youtube,
    get_youtube_service,
    has_youtube_credentials,
    plan_youtube_sync,
    sync_youtube_playlists,
)

st.set_page_config(page_title="Telegram Music Collector", page_icon="🎧", layout="wide")
st.title("🎧 Telegram Music Collector")
st.caption("Пакетная обработка Telegram JSON. Никакого фонового мониторинга.")

db = Database()
uploaded = st.file_uploader("Загрузи JSON-экспорт Telegram Desktop", type=["json"])
if uploaded:
    try:
        data = json.loads(uploaded.getvalue().decode("utf-8-sig"))
        messages = data.get("messages", []) or [m for chat in data.get("chats", {}).get("list", []) for m in chat.get("messages", [])]
        senders = {}
        for m in messages:
            if m.get("type", "message") == "message" and m.get("from_id"):
                senders[str(m["from_id"])] = str(m.get("from") or m["from_id"])
        opts = {"Все участники": None}
        opts.update({f"{name} ({sid})": sid for sid,name in senders.items()})
        peer_sender_id = f"user{data.get('id')}" if data.get("id") is not None else None
        default_index = next((i for i, label in enumerate(opts) if opts[label] == peer_sender_id), 0)
        selected = st.selectbox("Чьи сообщения обрабатывать?", list(opts), index=default_index,
                                help="По умолчанию выбран собеседник из экспорта, если его ID совпадает с ID личного чата.")
        sender_id = opts[selected]
        links = extract_from_export(data, sender_id=sender_id)
        known = {r[0] for r in db.conn.execute("SELECT url_key FROM links")}
        new_items = list({x.url: x for x in links if x.url not in known}.values())
        retry_items = []
        for item in links:
            if item.url in known:
                state = db.conn.execute("""SELECT 1
                    FROM links l
                    WHERE l.url_key=?
                      AND (l.status='new' OR EXISTS (
                        SELECT 1 FROM link_media lm
                        JOIN media m ON m.id=lm.media_id
                        WHERE lm.link_id=l.id AND m.metadata_status='unavailable'
                      ))""", (item.url,)).fetchone()
                if state:
                    retry_items.append(item)
        to_process = list({x.url: x for x in (new_items + retry_items)}.values())
        recheck_items = youtube_recheck_candidates(links, db)
        manual_review_rows = youtube_manual_review_candidates(links, db)
        manual_approval_rows = youtube_manual_approval_candidates(links, db)
        st.session_state["tmc_pending_count"] = len(to_process)
        a,b,c = st.columns(3)
        a.metric("Ссылок в экспорте", len(links)); b.metric("Новых ссылок", len(new_items)); c.metric("Повторить неудачные", len(retry_items))
        if to_process:
            st.subheader("Новые ссылки и неудачные предыдущие попытки")
            st.dataframe(pd.DataFrame([{"Платформа":x.platform,"Предварительный тип":x.content_type,"Отправитель":x.sender,"URL":x.url} for x in to_process]), width="stretch", hide_index=True)
            if st.button("Проанализировать новые ссылки", type="primary"):
                progress = st.progress(0, text="Сохраняю новые ссылки…")
                with st.spinner("Получаю метаданные и определяю тип контента и жанр…"):
                    result = import_data(data, db, sender_id=sender_id)
                    rows = analyze_links(to_process, db, only_new=False)
                    progress.progress(100, text="Анализ завершён")
                progress.empty()
                st.session_state["tmc_last_analysis"] = rows
                st.session_state["tmc_last_analysis_count"] = len(rows)
                st.success(f"Добавлено в локальную коллекцию: {result['new_links']}. Проанализировано или повторно проверено: {len(rows)}.")
                st.rerun()
        else:
            st.info("Новых ссылок и неудачных предыдущих обработок нет.")
        if recheck_items:
            st.caption(
                f"Найдено ссылок YouTube для повторной проверки с текущим API-ключом: "
                f"{len(recheck_items)}."
            )
            if os.getenv("YOUTUBE_API_KEY"):
                if st.button("Перепроверить спорные YouTube-ссылки"):
                    with st.spinner(
                        f"Повторно проверяю {len(recheck_items)} ссылок через YouTube Data API…"
                    ):
                        rows = analyze_links(recheck_items, db, only_new=False)
                    st.session_state["tmc_last_analysis"] = rows
                    st.session_state["tmc_last_analysis_count"] = len(rows)
                    st.rerun()
            else:
                st.info(
                    "Добавь YOUTUBE_API_KEY в .env и перезапусти приложение, "
                    "чтобы повторная проверка могла получить категории видео."
                )
        if manual_review_rows:
            st.subheader(f"Ручная проверка YouTube-видео ({len(manual_review_rows)})")
            st.caption(
                "YouTube относит эти ролики к другой категории. Отметь только те, "
                "которые действительно являются музыкой; они попадут в общий плейлист."
            )
            genre_options = [
                "General",
                *[
                    row[0]
                    for row in db.conn.execute(
                        """SELECT DISTINCT genre FROM media
                        WHERE genre IS NOT NULL AND genre!='' AND genre!='General'
                        ORDER BY genre COLLATE NOCASE"""
                    )
                ],
            ]
            review_by_url = {row["url"]: row for row in manual_review_rows}
            review_frame = pd.DataFrame(
                [
                    {
                        "URL": row["url"],
                        "Добавить как музыку": False,
                        "Жанр": row["genre"] if row["genre"] in genre_options else "General",
                        "Название": row["title"],
                        "Канал": row["creator"],
                    }
                    for row in manual_review_rows
                ]
            )
            with st.form("manual_youtube_music_review"):
                edited_reviews = st.data_editor(
                    review_frame,
                    column_config={
                        "Добавить как музыку": st.column_config.CheckboxColumn(
                            "Это музыка",
                            help="Отметь только музыкальные ролики.",
                        ),
                        "Жанр": st.column_config.SelectboxColumn(
                            "Жанр",
                            options=genre_options,
                            required=True,
                        ),
                    },
                    disabled=["URL", "Название", "Канал"],
                    hide_index=True,
                    width="stretch",
                )
                approve_submitted = st.form_submit_button(
                    "Добавить отмеченные в общий плейлист"
                )
            if approve_submitted:
                selected_reviews = [
                    row
                    for row in edited_reviews.to_dict("records")
                    if row["Добавить как музыку"]
                ]
                if not selected_reviews:
                    st.warning("Сначала отметь ролики, которые действительно являются музыкой.")
                else:
                    for row in selected_reviews:
                        candidate = review_by_url[row["URL"]]
                        db.approve_music(
                            candidate["media_id"],
                            None if row["Жанр"] == "General" else row["Жанр"],
                        )
                    st.success(
                        f"Добавлено в музыкальную коллекцию вручную: {len(selected_reviews)}."
                    )
                    st.rerun()

        if manual_approval_rows:
            st.subheader(f"Ручные подтверждения ({len(manual_approval_rows)})")
            approved_by_url = {row["url"]: row for row in manual_approval_rows}
            approval_frame = pd.DataFrame(
                [
                    {
                        "URL": row["url"],
                        "Отменить подтверждение": False,
                        "Жанр": row["genre"],
                        "Название": row["title"],
                        "Канал": row["creator"],
                    }
                    for row in manual_approval_rows
                ]
            )
            with st.form("manual_youtube_music_revoke"):
                edited_approvals = st.data_editor(
                    approval_frame,
                    column_config={
                        "Отменить подтверждение": st.column_config.CheckboxColumn(
                            "Снять подтверждение"
                        )
                    },
                    disabled=["URL", "Жанр", "Название", "Канал"],
                    hide_index=True,
                    width="stretch",
                )
                revoke_submitted = st.form_submit_button(
                    "Снять отмеченные подтверждения"
                )
            if revoke_submitted:
                selected_approvals = [
                    row
                    for row in edited_approvals.to_dict("records")
                    if row["Отменить подтверждение"]
                ]
                if not selected_approvals:
                    st.warning("Сначала отметь подтверждения, которые нужно отменить.")
                else:
                    for row in selected_approvals:
                        db.revoke_music_approval(
                            approved_by_url[row["URL"]]["media_id"]
                        )
                    st.success(
                        f"Снято ручных подтверждений: {len(selected_approvals)}."
                    )
                    st.rerun()
    except Exception as exc:
        st.error(f"Не удалось обработать JSON: {exc}")

rows = st.session_state.get("tmc_last_analysis", [])
if rows:
    st.divider()
    analyzed_count = st.session_state.get("tmc_last_analysis_count", len(rows))
    st.subheader(f"Результат последнего анализа ({analyzed_count} ссылок)")
    st.caption("Показатели ниже относятся только к последнему запуску, а не ко всей библиотеке.")
    pending_count = st.session_state.get("tmc_pending_count", 0)
    if pending_count:
        st.info(f"В текущем экспорте ещё ожидают анализа или повтора: {pending_count}.")
    frame = pd.DataFrame(rows)
    st.dataframe(frame[["title","creator","content_type","genre","subgenre","confidence","decision","reason","url"]], width="stretch", hide_index=True)
    candidate_music = frame[frame.content_type.isin(["music_track","music_video"])]
    eligible = candidate_music[candidate_music.confidence >= AUTO_ADD_CONFIDENCE]
    excluded = frame[~frame.index.isin(eligible.index)]
    x,y,z = st.columns(3)
    x.metric("Музыка", len(eligible)); y.metric("В общий + жанровый", int((eligible.genre != "General").sum())); z.metric("В общий без жанра", int((eligible.genre == "General").sum()))
    with st.expander(f"Не добавлять автоматически ({len(excluded)})"):
        st.dataframe(excluded[["title","creator","content_type","reason","url"]], width="stretch", hide_index=True)

st.divider(); st.subheader("Локальная библиотека")
stats = db.stats()
a,b,c,d = st.columns(4)
a.metric("Уникальные ссылки", stats["links"]); b.metric("Музыкальные записи", stats["music"]); c.metric("Нуждаются в проверке", stats["needs_review"]); d.metric("Локальные плейлисты", stats["local_playlists"])
playlist_rows = db.conn.execute("SELECT p.name,COUNT(pi.media_id) FROM playlists p LEFT JOIN playlist_items pi ON pi.playlist_id=p.id WHERE p.platform='local' GROUP BY p.id ORDER BY p.name").fetchall()
if playlist_rows:
    st.write(
        "Локальные подборки по жанрам остаются в приложении; в YouTube отправляется "
        "только общий список с треками, сгруппированными по жанру."
    )
    st.dataframe(pd.DataFrame(playlist_rows, columns=["Плейлист", "Треков"]), width="stretch", hide_index=True)
with st.expander("Настройка точного распознавания YouTube"):
    st.write("Для точной фильтрации обычных YouTube-видео рекомендуется YouTube Data API key. Без него YouTube oEmbed даёт название и канал, но не категорию видео; неоднозначные ссылки отправляются на проверку, а не попадают в плейлисты.")
    st.code("YOUTUBE_API_KEY=твой_ключ", language="bash")
st.caption(f"Автодобавление требует уверенности не ниже {AUTO_ADD_CONFIDENCE:.2f}. Музыка с неизвестным жанром получает General и попадает в общий плейлист; сомнительные ссылки остаются на проверке.")

st.divider()
with st.expander("Синхронизация YouTube / YouTube Music"):
    st.write(
        "Синхронизация использует один приватный YouTube-плейлист «Рекомендации друга». "
        "Подтверждённые видео добавляются подряд группами по жанру; YouTube не показывает "
        "отдельные заголовки жанров внутри плейлиста. Видео появятся в YouTube Music, если "
        "поддерживаются этим сервисом. Другие плейлисты аккаунта не изменяются и не удаляются."
    )
    client_secrets = Path(
        os.getenv("TMC_YOUTUBE_CLIENT_SECRETS", "client_secret.json")
    )
    if not client_secrets.is_file():
        st.info(
            "Сначала настрой OAuth-клиент Google: включи YouTube Data API v3 в Google Cloud, "
            "создай OAuth Client типа Desktop app и положи скачанный JSON в "
            f"`{client_secrets}`. Этот файл не добавляется в Git."
        )
    try:
        youtube_connected = has_youtube_credentials()
        credential_store_ready = True
    except YouTubeSyncError as exc:
        st.error(str(exc))
        youtube_connected = False
        credential_store_ready = False

    if youtube_connected:
        st.success("Google аккаунт подключён. OAuth-токен хранится в защищённом хранилище Windows.")
        if st.button("Удалить сохранённое подключение Google"):
            try:
                disconnect_youtube()
                st.session_state.pop("tmc_youtube_plan", None)
                st.success("Локальный OAuth-токен удалён. Доступ приложения можно отозвать в настройках Google.")
                st.rerun()
            except YouTubeSyncError as exc:
                st.error(str(exc))
    elif client_secrets.is_file() and credential_store_ready:
        if st.button("Подключить Google аккаунт"):
            with st.spinner("Открой окно Google и подтверди доступ к YouTube…"):
                try:
                    connect_youtube(client_secrets)
                except YouTubeSyncError as exc:
                    st.error(str(exc))
                else:
                    st.success("Google аккаунт подключён.")
                    st.rerun()

    if youtube_connected:
        if st.button("Подготовить план синхронизации", type="primary"):
            try:
                plan = plan_youtube_sync(db, get_youtube_service())
                st.session_state["tmc_youtube_plan"] = [
                    {
                        "name": item.name,
                        "videos": item.video_count,
                        "already_present": item.already_present,
                        "to_add": item.to_add,
                        "will_create": item.will_create,
                        "skipped": item.skipped_local_items,
                        "items_to_add": item.items_to_add,
                    }
                    for item in plan
                ]
            except YouTubeSyncError as exc:
                st.error(str(exc))

        plan_rows = st.session_state.get("tmc_youtube_plan")
        if plan_rows is not None:
            if not plan_rows:
                st.info("Локальных плейлистов для синхронизации пока нет.")
            else:
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Локальный плейлист": row["name"],
                                "YouTube-видео": row["videos"],
                                "Уже есть": row["already_present"],
                                "Будет добавлено": row["to_add"],
                                "Будет создан": "Да" if row["will_create"] else "Нет",
                                "Пропущено (не YouTube)": row["skipped"],
                            }
                            for row in plan_rows
                        ]
                    ),
                    width="stretch",
                    hide_index=True,
                )
                pending_tracks = [
                    {
                        "Плейлист": row["name"],
                        "Жанр": genre,
                        "Название": title,
                        "Исполнитель / канал": creator,
                    }
                    for row in plan_rows
                    for _, genre, title, creator in row["items_to_add"]
                ]
                if pending_tracks:
                    with st.expander(f"Видео для добавления ({len(pending_tracks)})"):
                        st.dataframe(
                            pd.DataFrame(pending_tracks),
                            width="stretch",
                            hide_index=True,
                        )
                can_sync = any(row["videos"] > 0 for row in plan_rows)
                with st.form("youtube_sync_confirmation"):
                    confirmed = st.checkbox(
                        "Подтверждаю создание одного приватного плейлиста и добавление показанных видео. "
                        "Существующие видео и плейлисты не удаляются."
                    )
                    submitted = st.form_submit_button(
                        "Подтвердить и синхронизировать",
                        disabled=not can_sync,
                    )
                if submitted and confirmed:
                    try:
                        result = sync_youtube_playlists(db, get_youtube_service())
                        st.session_state["tmc_youtube_last_sync"] = result
                        st.session_state.pop("tmc_youtube_plan", None)
                        st.rerun()
                    except YouTubeSyncError as exc:
                        st.error(str(exc))

    last_sync = st.session_state.get("tmc_youtube_last_sync")
    if last_sync:
        st.success(
            f"Синхронизация завершена: создано плейлистов — {last_sync['playlists_created']}, "
            f"добавлено видео — {last_sync['items_added']}, уже было — "
            f"{last_sync['items_already_present']}, ошибок добавления — {last_sync['items_failed']}."
        )
        for error in last_sync["errors"]:
            st.warning(error)

with st.expander("SoundCloud"):
    st.info(
        "Официальное создание плейлистов SoundCloud требует зарегистрированного API-приложения; "
        "по текущим правилам SoundCloud для регистрации нужен Artist Pro. У вас его нет, поэтому "
        "я не включаю неофициальные методы авторизации. Ссылки SoundCloud можно по-прежнему "
        "импортировать и хранить локально."
    )
