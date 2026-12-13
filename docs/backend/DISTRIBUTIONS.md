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

## Fora d'abast

Notificacions (#177), historial de l'entitat (#178) i imports rebuts (#179).
