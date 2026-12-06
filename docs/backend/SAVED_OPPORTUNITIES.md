# Oportunitats guardades — backend #138 i #139 / US02.4

## Contracte

- `PUT /api/opportunities/{id}/saved`: guarda per al compte de la cookie; `204` sense cos, també si ja estava guardada. Només s'accepta `status=published` (incloses les finançades o vençudes que encara tenen aquest estat). Una oportunitat inexistent, pendent, rebutjada o tancada respon `404 Opportunity not available`.
- `DELETE /api/opportunities/{id}/saved`: elimina només el marcador propi; `204` també si no existia. Permet eliminar després d'un canvi d'estat.
- Les dues operacions exigeixen sessió (`401`). No accepten cap identificador d'usuari del client. Un error d'integritat retorna `409` amb rollback.
- `GET /api/opportunities` i `GET /api/opportunities/{id}` inclouen `saved: boolean`. Sense sessió vàlida és `false`; amb sessió només reflecteix la relació del compte autenticat. Les respostes porten `Cache-Control: no-store`.
- La clau primària composta `(user_id, opportunity_id)` evita duplicats. Les claus foranes eliminen els marcadors quan s'elimina el compte o l'oportunitat. El PUT bloqueja la fila de l'oportunitat per validar-ne l'estat i inserir dins de la mateixa transacció.

Exemple de fragment de resposta: `{"id": 15, "saved": true}`. La resta del catàleg i del detall conserven els camps previs.

La redirecció al login i l'estil dels marcadors corresponen al frontend.

## Cobertura dels criteris

| Criteri | Comprovació |
|---|---|
| Model, unicitat, persistència i cascada | Migració generada amb Alembic; `test_database_uniqueness_and_cascade` |
| Guardar sense duplicats | `test_save_is_persistent_idempotent_and_private`, `test_simultaneous_saves_do_not_duplicate` |
| Eliminar només del compte propi | `test_delete_is_private_and_idempotent` |
| Només publicades | `test_only_published_can_be_saved_but_closed_can_be_removed`, `test_expired_or_funded_published_opportunity_can_be_saved`, prova unitària de la regla |
| Autenticació | `test_authentication` i protecció global de rutes |
| Indicador saved als dos tipus de detall i catàleg | `test_save_is_persistent_idempotent_and_private`, `test_business_detail_has_personal_saved_flag` |
| Rollback | `test_commit_failure_rolls_back` |
| Seed E2E | Dos comptes amb marcadors propis, autocomprovació dels detalls autenticats i anònims |

## Llista privada amb cerca i filtres (#139)

`GET /api/opportunities?saved_only=true` retorna un array amb les mateixes
targetes que el catàleg i `saved=true`. La cookie identifica el compte;
no s'accepta un compte alternatiu del client. Requereix sessió vàlida (`401`).
La resposta buida és `200 []`, amb `Cache-Control: no-store`.

Es poden combinar `name` (màxim 255 caràcters) i `type=real_estate|equity`.
S'aplica la mateixa cerca del catàleg: sense distinció de majúscules ni accents,
amb tolerància a errors quan no hi ha coincidències directes. La cerca només
examina les oportunitats guardades del compte i del tipus seleccionat.
Els paràmetres invàlids retornen `422`. L'ordre és de creació més recent primer.

Es conserven les publicades encara que hagin arribat a l'objectiu o vençut,
i les tancades. Les pendents o rebutjades no s'exposen. El detall continua
accessible amb el seu contracte existent, i es pot eliminar el marcador.
Sense `saved_only`, o amb `false`, el catàleg manté el filtre d'oportunitats
que encara es poden finançar i l'accés públic habitual.

El contracte de targeta incorpora dos camps additius, també al catàleg:

- `status`: estat persistent (`draft`, `published`, `rejected`, `closed`).
- `funding_status`: estat vigent calculat amb la regla comuna de cartera i
  compromisos (`pending_review`, `rejected`, `closed`, `funded`, `expired`,
  `in_funding`). El tancament té prioritat, i assolir l'objectiu preval sobre
  el venciment del termini.

No cal migració: es reutilitzen la taula de marcadors i les dades existents.
La pantalla, els textos buits i les accions visuals corresponen a frontend #120.

### Cobertura de #139

`test_saved_listing_integration.py` cobreix sessió absent/invàlida/caducada,
llista buida, privacitat, persistència entre sessions, eliminació, igualtat de
contracte amb el catàleg, cerca amb accents i errades, filtre de tipus combinat,
paràmetres invàlids i conservació dels estats no finançables.
`test_saved_listing_unit.py` cobreix el càlcul i la prioritat dels estats.
El seed guarda oportunitats dels dos tipus i en estats diversos, comprova la
llista privada, la cerca, el filtre de tipus i la necessitat d'autenticació.
