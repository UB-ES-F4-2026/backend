# Repartir fons entre els inversors — backend #176 / US08.1

## Contracte per a frontend #163

`POST /api/opportunities/{id}/distributions`, amb cookie de sessió:

```json
{"amount_cents": 930000, "idempotency_key": "6f1c2f0e-8f5b-4c62-9d0a-0d5c7a3f1b11"}
```

- `amount_cents`: enter positiu, en cèntims. No s'accepten text ni decimals.
- `idempotency_key`: UUID obligatori. El client en genera un en obrir el resum de
  confirmació i **el reutilitza si reintenta el mateix repartiment**. Un
  repartiment nou o un import diferent en necessita un altre.

`201` retorna el repartiment i el saldo actualitzat de l'entitat, amb
`Cache-Control: no-store`. No inclou identitats ni imports d'altres inversors.

```json
{
  "distribution": {
    "id": 12,
    "opportunity_id": 34,
    "amount_cents": 930000,
    "created_at": "2026-12-13T16:00:00Z"
  },
  "investors_count": 37,
  "promoter_share_cents": 46500,
  "wallet": {"available_cents": 1616500, "committed_cents": 0, "currency": "eur"}
}
```

- `investors_count`: comptes amb inversions completades, inclosa l'entitat si hi
  ha invertit. També compta els que reben 0 cèntims perquè l'import és molt petit.
- `promoter_share_cents`: part que torna a l'entitat com a inversora; 0 si no hi
  ha invertit. `wallet.available_cents` ja la inclou.

| Codi | Cos | Traducció del frontend |
|---|---|---|
| 401 | `detail: Invalid or missing session` | Flux de sessió |
| 403 | `detail: A promoting entity is required` | Accés denegat |
| 404 | `detail: Opportunity not found` | Inexistent o d'una altra entitat |
| 409 | `code: insufficient_balance` | «No tienes saldo disponible suficiente.» |
| 409 | `code: acquisition_not_completed` | «No se ha podido realizar el reparto. Inténtalo de nuevo.» |
| 409 | `code: idempotency_key_reused` | El mateix missatge genèric: la clau ja s'ha fet servir amb un altre import |
| 422 | Validació de FastAPI/Pydantic | «Introduce un importe válido.» |

Els 409 conserven `detail` com a text i hi afegeixen `code` al mateix nivell:

```json
{"detail": "Insufficient available balance", "code": "insufficient_balance"}
```

### Reintents

Repetir la petició amb la mateixa clau i el mateix import retorna el mateix
repartiment i el mateix `201`, sense tornar a moure saldo; `wallet` porta el saldo
del moment del reintent. Si es perd la resposta o arriba un error de xarxa, el
client pot reintentar amb la mateixa clau. Un error no desa la clau: també es pot
reintentar després d'un 409 o un 500.

### «Mis oportunidades»

Cada element de `GET /api/me/opportunities` i el detall
`GET /api/me/opportunities/{id}` inclouen:

- `can_distribute`: si es mostra «Repartir fondos».
- `investors_count`: nombre d'inversors. Ja era a la llista; és nou al detall.
- `acquisition_completed_at`: data de compleció, o `null`.

## Càlcul

Es reparteix en proporció al total d'inversions completades i no retirades de cada
compte. Cada part es trunca a cèntims i els que sobren s'assignen d'un en un als
residus més grans. Només es fan servir enters.

En cas d'empat té prioritat la inversió completada més antiga. Completar una
adquisició posa la mateixa `completed_at` a totes les inversions, de manera que
l'ordre el decideix quan es va fer l'aportació (`created_at` i després `id`).

## Transacció i concurrència

Es bloqueja l'oportunitat i després els wallets de l'entitat i dels inversors per
`user_id` ascendent, el mateix ordre que en completar una adquisició. El saldo ha
de cobrir tot l'import, encara que una part torni a l'entitat. Descompte, abonaments
i registres es confirmen en un únic commit; qualsevol error fa rollback de tot.

## Persistència

Migració 53b688b51b43: `distributions` (oportunitat, compte, import, clau i data),
amb la clau única per oportunitat, i `distribution_shares` (repartiment, usuari i
import), amb una part per compte. Les parts de 0 cèntims no es desen. El downgrade
elimina les dues taules, però es bloqueja si hi ha repartiments: els saldos ja
abonats quedarien sense justificar.

## Notificacions — backend #177, contracte per a frontend #164

En la mateixa transacció del repartiment, cada inversor amb una part superior a 0
cèntims rep una notificació. L'entitat que reparteix no en rep cap, encara que hi
hagi invertit. Si el repartiment falla no se'n crea cap, i repetir la petició amb
la mateixa clau no en crea de noves.

`GET /api/me/notifications` barreja novetats i repartiments, del més recent al més
antic. Tots els elements porten `type`:

```json
{
  "unread_count": 2,
  "notifications": [
    {
      "id": 41, "type": "distribution",
      "opportunity_id": 34, "opportunity_title": "Residencial Poblenou",
      "title": null, "preview": null, "amount_cents": 46500,
      "published_at": "2026-12-13T16:00:00Z", "is_read": false
    },
    {
      "id": 31, "type": "announcement",
      "opportunity_id": 7, "opportunity_title": "Piso en Girona",
      "title": "Avance de las obras", "preview": "Las obras han comenzado.",
      "amount_cents": null,
      "published_at": "2026-12-07T18:42:10Z", "is_read": false
    }
  ]
}
```

| Camp | `announcement` | `distribution` |
|---|---|---|
| `title` | Títol de la novetat | `null` |
| `preview` (llista) / `message` (detall) | Text de la novetat | `null` |
| `amount_cents` | `null` | Import que ha rebut l'usuari |
| `published_at` | Data de publicació | Data del repartiment |

El backend no redacta cap text per als repartiments: el frontend el compon amb
`opportunity_title` i `amount_cents`. Mai s'hi inclou el total repartit ni la part
d'un altre inversor.

`GET /api/me/notifications/{id}` retorna els mateixos camps, amb `message` en lloc
de `preview`, i la deixa llegida. La lectura, els 401 i els 404 funcionen igual per
als dos tipus.

**Ordre de publicació:** el frontend anterior a la #164 exigeix `title` i `preview`
de text i, si en falta un, mostra un error en lloc de tota la llista. La #164 s'ha de
publicar abans que la #163, o alhora: fins llavors no es pot repartir des de la web.

Migració 460968064549: `notifications.distribution_id`, amb una notificació com a
màxim per usuari i repartiment i la restricció que cada una sigui d'una novetat o
d'un repartiment. Les existents es conserven. El downgrade només elimina els avisos
de repartiment, no els repartiments.

## Consulta dels repartiments — US08.2

Contracte perquè l'entitat promotora consulti a «Mis oportunidades» quant ha
repartit en cada oportunitat pròpia i quan.

### Total repartit

Cada element de `GET /api/me/opportunities` i el detall
`GET /api/me/opportunities/{id}` inclouen `distributed_cents`: la suma dels
repartiments de l'oportunitat, en cèntims, o `0` si encara no n'hi ha cap. Una
oportunitat sense l'adquisició completada no en pot tenir cap i sempre hi porta
`0`: el frontend decideix si mostra la informació de repartiments amb
`acquisition_completed_at`, no amb el total.

### Historial

`GET /api/me/opportunities/{id}/distributions`, amb cookie de sessió, retorna
els repartiments de l'oportunitat pròpia, del més recent al més antic, amb
`Cache-Control: no-store`:

```json
[
  {"id": 13, "opportunity_id": 34, "amount_cents": 250000, "created_at": "2026-12-20T09:30:00Z"},
  {"id": 12, "opportunity_id": 34, "amount_cents": 930000, "created_at": "2026-12-13T16:00:00Z"}
]
```

- Cada element té la mateixa forma que `distribution` de la resposta del `POST`:
  el frontend pot afegir el repartiment nou al capdavant de l'historial sense
  tornar-lo a llegir.
- `amount_cents` és el total repartit, no la part de cap inversor. No hi ha cap
  identitat ni import per inversor.
- Sense repartiments, `[]`, també si l'adquisició no s'ha completat.
- Un reintent amb la mateixa clau no hi afegeix cap element, i un repartiment
  rebutjat (409, 500) no hi apareix.
- Dos repartiments amb el mateix `created_at` s'ordenen per `id` descendent.

| Codi | Cos | Quan |
|---|---|---|
| 401 | `detail: Invalid or missing session` | Sense sessió o caducada |
| 403 | `detail: A promoting entity is required` | El compte no té entitat promotora |
| 404 | `detail: Opportunity not found` | Inexistent o d'una altra entitat |

## Imports rebuts per l'inversor — US08.3

Contracte de «Mis inversiones» (backend #179, frontend #166).
`GET /api/me/commitments`, amb cookie de sessió i `Cache-Control: no-store`:

```json
{
  "summary": {
    "total_committed_cents": 100000,
    "commitments_count": 1,
    "in_funding_count": 1,
    "total_invested_cents": 200000,
    "total_received_cents": 3100
  },
  "commitments": [
    {
      "id": 57, "amount_cents": 100000, "created_at": "2026-12-10T11:20:00Z",
      "estimated_equity": "0.0333", "can_retire": true,
      "opportunity": {"id": 41, "title": "Expansión de BioPack", "...": "..."}
    }
  ],
  "investments": [
    {
      "opportunity": {
        "id": 34, "title": "Residencial Poblenou", "type": "real_estate",
        "funding_status": "funded", "target_amount_cents": 6000000,
        "committed_cents": 6000000, "deadline": "2026-11-30T23:00:00Z", "is_public": true
      },
      "completed_at": "2026-11-01T10:00:00Z",
      "estimated_equity": null,
      "invested_cents": 200000,
      "received_cents": 3100,
      "contributions": [
        {"id": 22, "amount_cents": 50000, "created_at": "2026-10-12T09:15:00Z"},
        {"id": 19, "amount_cents": 150000, "created_at": "2026-10-03T17:40:00Z"}
      ],
      "distributions": [
        {"id": 13, "amount_cents": 1550, "created_at": "2026-12-01T09:30:00Z"},
        {"id": 12, "amount_cents": 1550, "created_at": "2026-11-03T16:00:00Z"}
      ]
    }
  ]
}
```

- `commitments`: només els compromisos reservats, un per aportació, com fins ara.
  **Ja no inclou les inversions completades ni el camp `completed_at`.** No porta
  cap dada de repartiments. `opportunity` té la mateixa forma a les dues llistes.
- `investments`: una sola entrada per oportunitat amb l'adquisició completada,
  de la completada més recent a la més antiga. Es pot identificar per `opportunity.id`.
- `invested_cents`: suma de les inversions completades i no retirades, la mateixa
  base amb què es calcula el repartiment. `estimated_equity` es calcula sobre aquest total.
- `contributions`: les aportacions que formen la inversió, de la més recent a la més antiga.
- `distributions`: els repartiments rebuts, del més recent al més antic. `amount_cents`
  és la part de l'usuari, mai el total repartit. `created_at` porta data i hora: es
  mostren totes dues.
- `received_cents`: suma de `distributions`. Sense repartiments, `0` i `[]`.
- Un repartiment en què a l'usuari li han correspost 0 cèntims no hi apareix.
- L'entitat que ha invertit en una oportunitat pròpia hi veu només la seva part.
- `commitments_count` i `in_funding_count` compten compromisos reservats;
  `total_invested_cents` i `total_received_cents` sumen totes les `investments`.
- L'estat buit de «Mis inversiones» és quan les dues llistes són buides.

Sense sessió o caducada, `401` amb `detail: Invalid or missing session`.

**Ordre de publicació:** el frontend anterior a la #166 només llegeix `commitments`
i deixaria de mostrar les inversions completades. S'han de publicar alhora.

