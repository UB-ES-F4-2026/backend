# Revisar oportunitats pendents — backend #188 / US07.1

## Decisions i abast

De la història (US07.1):

- **Rebutjar retorna l'aportació inicial** (criteri 6). L'import reservat torna
  al saldo disponible del promotor dins la mateixa transacció que el rebuig i una
  sola vegada, com la cancel·lació de la US06.2. Si no, quedaria reservat per
  sempre: l'aportació inicial no es pot retirar i una oportunitat rebutjada ja
  no es pot cancel·lar ni editar.
- **Una oportunitat amb el termini vençut no es pot aprovar**, només rebutjar
  (criteri 10): publicar-la la mostraria directament com a «Plazo finalizado».
- **La decisió és definitiva.** Una rebutjada no es pot editar, cancel·lar ni
  tornar a enviar a revisió: les rutes corresponents responen `409` (vegeu
  [Decisió definitiva](#decisió-definitiva)).
- **«Mis oportunidades» llista les rebutjades** amb `funding_status` `rejected`
  (criteri 6). Abans les que no s'havien arribat a publicar no hi sortien; ara
  hi surten, però no compten com a publicades ni com a pendents de revisió.
- **Rebuig sense motiu.** La història no en demana cap.

D'implementació, on la història no entra en detall:

- **La versió només augmenta quan l'edició canvia alguna cosa**: dades, imatges
  o aportació inicial. Desar sense canvis no escriu res i no invalida la
  decisió del moderador (criteri 9).
- **Prioritat dels conflictes**: `not_pending`, després `opportunity_changed` i
  finalment `deadline_passed` (vegeu la taula d'errors).
- **La fitxa de moderació serveix qualsevol oportunitat**, no només les
  pendents: la US07.2 hi consulta les adquisicions finançades.

## Contracte per al frontend

Totes les rutes depenen de `CurrentModerator` i responen amb
`Cache-Control: no-store`.

### `GET /api/moderation/opportunities/pending`

Les oportunitats pendents de revisió (`status` `draft`), immobiliàries i
empresarials, tinguin el termini que tinguin. Són les mateixes que compta
`pending_review_count` del panell. Primer les que fa més temps que esperen
(data de creació). Les aprovades, rebutjades i cancel·lades no hi surten.

```json
[
  {
    "id": 42,
    "title": "Rehabilitació Carrer Major",
    "type": "real_estate",
    "promoter_legal_name": "Promotora Exemple SL",
    "version": 1
  }
]
```

`version` és la que s'envia en decidir des de la llista. Sense pendents, `[]`.

### `GET /api/moderation/opportunities/{id}`

La ruta de la US07.2 es manté per a qualsevol oportunitat, també les finançades
de les adquisicions. Retorna la mateixa fitxa que el detall públic més `version`,
la versió actual. La fitxa i la versió surten de la mateixa lectura. El detall
públic no exposa la versió.

### `POST /api/moderation/opportunities/{id}/approve` i `.../reject`

```json
{"version": 1}
```

`version` és un enter estricte `>= 1`; no s'accepten altres camps (`422`).

`200` retorna l'oportunitat tal com queda:

```json
{
  "id": 42,
  "title": "Rehabilitació Carrer Major",
  "type": "real_estate",
  "status": "published",
  "date_published": "2026-12-14T10:00:00Z",
  "reviewed_at": "2026-12-14T10:00:00Z"
}
```

- **Aprovar** la publica al catàleg amb `date_published` i el promotor la veu
  publicada i en finançament. Si té una aportació inicial, conserva el mateix
  import i es compta una sola vegada: no es torna a reservar.
- **Rebutjar** la deixa a `rejected`, fora del catàleg i del detall públic
  (`404`), i el promotor la veu a «Mis oportunidades» amb `funding_status`
  `rejected`. Els seus compromisos vigents, inclosa l'aportació inicial, tornen al
  saldo disponible amb `retired_at` igual a `reviewed_at`. `date_published`
  continua a `null`.

Errors:

| Codi | Cos | Missatge del frontend |
|---|---|---|
| 401 | `{"detail": "Invalid or missing session"}` | Redirigeix a l'inici de sessió (criteri 12) |
| 403 | `{"detail": "Moderator required"}` | Redirigeix a la pàgina d'inici, sense missatge de permisos (criteri 12) |
| 404 | `{"detail": "Opportunity not found"}` | «No se ha podido guardar la decisión. Inténtalo de nuevo.» (criteri 11) |
| 409 | `{"detail": "Opportunity is not pending review", "code": "not_pending"}` | «Esta oportunidad ya no está pendiente de revisión.» (criteri 8) |
| 409 | `{"detail": "Opportunity has changed", "code": "opportunity_changed"}` | «La oportunidad ha cambiado. Revisa los datos antes de continuar.» (criteri 9) |
| 409 | `{"detail": "Opportunity deadline has passed", "code": "deadline_passed"}` | «El plazo de esta oportunidad ya ha finalizado. No se puede publicar.» (criteri 10) |
| 422 | Validació de FastAPI/Pydantic | «No se ha podido guardar la decisión. Inténtalo de nuevo.» (criteri 11) |

Els conflictes porten `code`, com els de la US08.1: el frontend els distingeix
pel codi, no pel text. Si se'n donen diversos, preval aquest ordre:

1. `not_pending`: ja s'ha aprovat, rebutjat o cancel·lat, hagi canviat o no.
2. `opportunity_changed`: el promotor la pot haver editada per allargar el termini.
3. `deadline_passed`: només en aprovar, quan `deadline <= ara`, com a `funding_status`.

Un error inesperat retorna `500` sense dades internes i no deixa cap canvi: el
frontend mostra el missatge de desar del criteri 11.

### Decisió definitiva

Una oportunitat rebutjada ja no és gestionable per a la US06.2 (`can_manage`
és `false` a «Mis oportunidades»), i cap ruta no la torna a revisió:

| Ruta | Resposta |
|---|---|
| `PATCH /api/opportunities/{id}` (editar) | `409` `{"detail": "Opportunity can no longer be modified"}` |
| `POST /api/opportunities/{id}/cancel` | `409` `{"detail": "Opportunity can no longer be modified"}` |
| `POST /api/moderation/opportunities/{id}/approve` o `/reject` | `409` `not_pending` |

No hi ha cap ruta per tornar a enviar una proposta a revisió.

## Transacció i concurrència

La decisió bloqueja l'oportunitat (`SELECT … FOR UPDATE`) abans de comprovar-la.
L'edició i la cancel·lació del promotor, i una altra decisió, també la
bloquegen primer. Per tant, o bé arriben abans i la decisió en veu el resultat
(`opportunity_changed` o `not_pending`), o bé esperen i la troben ja resolta.
Així es conserva la primera decisió. El rebuig reutilitza
`retire_commitments_by_user` de la cancel·lació, amb el mateix ordre de
bloqueig: oportunitat, wallet i compromisos.

Tot es desa en un únic commit: estat, `date_published`, `reviewed_by_id`,
`reviewed_at` i, en rebutjar, el retorn de l'aportació. Qualsevol error fa
rollback de tot.

## Persistència

Migració `36a941beb76a`, sobre `460968064549`. Afegeix a `opportunities`:

- `version`, un enter no nul amb valor per defecte 1 i la restricció `version >= 1`.
  Les oportunitats existents comencen a 1. `edit_opportunity` l'incrementa quan
  l'edició canvia alguna cosa.
- `reviewed_by_id`, clau forana a `users` amb `SET NULL`: si s'esborra el compte
  del moderador, la decisió i la data es conserven.
- `reviewed_at`, amb la restricció que un revisor sempre té data.

L'estat `rejected` ja existia. El downgrade elimina les tres columnes i
conserva l'estat de totes les oportunitats.

## Panell de moderació

`pending_review_count`, les «Actividades pendientes» i `has_pending_moderation`
de `/api/auth/me` comparteixen la definició `pending_review()`. Una oportunitat
aprovada o rebutjada deixa de comptar-hi sense cap canvi addicional.

## Seed E2E

- Les oportunitats que es publiquen en el moment del seed (adquisicions i
  conjunts de repartiment) s'aproven per la ruta nova.
- La publicació amb data passada continua per SQL, perquè l'aprovació publica
  amb la data actual. Registra la revisió de `moderadora.e2e` amb `reviewed_at`
  igual a `date_published`. Les del catàleg heretat continuen sense revisor.
- «Proyecto Rechazado No Visible» es rebutja per la ruta nova. Abans,
  `promotora.e2e` l'edita: la moderadora rebutja la versió 2.
- `verify_e2e_data` comprova que la llista de pendents coincideix amb el panell
  i que la rebutjada surt a «Mis oportunidades» de `promotora.e2e` com a `rejected`.

## Proves

- `tests/test_opportunity_review_unit.py`: prioritat dels conflictes i límit del termini.
- `tests/test_opportunity_review_integration.py`:
  - la llista i la fitxa;
  - aprovar i rebutjar, i l'aportació inicial (conservada en aprovar i retornada en rebutjar);
  - el termini vençut i la versió;
  - les decisions simultànies, i l'edició i la cancel·lació concurrents;
  - el bloqueig d'una rebutjada, els permisos, els cossos no vàlids i el rollback;
  - el panell, i el revisor esborrat.
- `tests/test_review_migration_integration.py`: valors per defecte, restriccions i downgrade.
- `tests/test_promoter_opportunities.py`: les rebutjades es llisten però no compten.
