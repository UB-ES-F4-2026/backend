# Adquisicions pendents — backend #147 / US07.2

## Base i coordinació amb #146

`task/147-adquisicions-pendents` penja de `feat/US07-2`. La feature incorpora
la base compartida de `feat/US07-0` integrada amb la PR #167. Es reutilitzen
`users.is_moderator`, la seva migració, `CurrentModerator` i la regla
`pending_acquisition()` de `app/core/moderation.py`.

## Contracte per a frontend #127

- `GET /api/moderation/acquisitions`: array complet de pendents, ordenat per
  `id` ascendent. Cada element té `id`, `title`, `type` (`real_estate` o
  `equity`), `target_amount_cents` i `committed_cents`. Imports en cèntims.
- `200 []` quan no hi ha pendents. No es confon un error amb una llista buida.
- `GET /api/moderation/opportunities/{id}`: mateixa resposta de detall
  immobiliari o empresarial que `GET /api/opportunities/{id}`, també per a
  oportunitats no públiques. La fitxa existent del frontend pot consumir
  aquest endpoint quan s'obre des de moderació; no cal un segon disseny.
  `date_published` admet NULL en els dos tipus de detall per representar
  correctament les oportunitats que encara no s'han publicat.
- Les dues rutes exigeixen la cookie: `401 Invalid or missing session` sense
  sessió vàlida, `403 Moderator required` si el compte no és moderador.
  Un id inexistent o sense dades de detall retorna `404 Oportunidad no disponible`;
  un id invàlid retorna `422`.
- Les respostes correctes de moderació porten `Cache-Control: no-store`.
- Les URLs d'imatges conserven el contracte existent. Les privades són
  consultables pel propietari i pels moderadors; per als altres usuaris i
  visitants continuen retornant `404`. Les respostes privades no es desen a la memòria cau.
- L'enllaç al nom, la finestra superposada de només consulta amb creu i scroll,
  el botó de retorn al panell i els textos d'estat corresponen al frontend.
  La #147 no executa cap compleció ni cap moviment de saldo.

Exemple de llista:

```json
[{"id":15,"title":"Adquisició finançada","type":"real_estate","target_amount_cents":30000000,"committed_cents":30000000}]
```

## Regla compartida i compleció

Una pendent és una oportunitat publicada amb capital compromès igual o superior
al seu objectiu i `acquisition_completed_at = NULL`. Assolir l'objectiu preval
sobre el venciment: una finançada continua pendent encara que passi el termini.
Les no finançades, fallides, pendents de revisió, rebutjades, tancades i
completades no surten a la llista. No es duplica aquesta regla a la consulta SQL.

La migració generada `6f285a8c33c6` afegeix `acquisition_completed_at`, nullable
i amb zona horària, sobre `8a2f4c6e1b90`. Les dades existents queden a NULL;
no es considera completada cap adquisició anterior sense evidència.
`downgrade` només elimina aquesta columna. La classificació, els recomptes del
panell i l'indicador d'auth/me també exclouen les completades.

La #148 haurà d'informar aquesta data en la mateixa transacció que completa
les inversions i consumeix el saldo reservat. El procediment acordat i implementat per la #148 és confirmar una operació
externa ja completada; vegeu [ACQUISITION_COMPLETION.md](ACQUISITION_COMPLETION.md).

## Criteris i comprovacions

- Consulta i imports dels dos tipus, objectiu exacte/superior i termini:
  `test_acquisition_query_integration.py` i `test_acquisitions_integration.py`.
- Exclusió d'estats i completades, coherència de llista, resum i indicador:
  `test_acquisitions_integration.py` i `test_acquisition_status_unit.py`.
- Contracte sense dades privades i tipus invàlid:
  `test_acquisition_query_unit.py`.
- Autenticació absent/invàlida/caducada, no moderadors i revocació del rol:
  `test_acquisitions_integration.py` i protecció global de rutes.
- Mateix detall per als dos tipus, detall privat, imatges i errors 404/422:
  `test_acquisitions_integration.py`.
- Migració reversible, preservació de files, NULL i zona horària:
  `test_acquisition_migration_integration.py`.
- Seed: es reutilitzen el moderador i «Nave Logística Objetivo Cumplido» de
  la #146, finançada amb compromisos reals. L'autocomprovació consulta la nova
  llista, la contrasta amb el panell i comprova els detalls públic i privat.
  La data de compleció queda a NULL: el seed de la #148 haurà de crear els
  casos completats amb inversions i saldos coherents amb el seu procediment.
