# Oportunitats guardades — backend #138 / US02.4

## Contracte

- `PUT /api/opportunities/{id}/saved`: guarda per al compte de la cookie; `204` sense cos, també si ja estava guardada. Només s'accepta `status=published` (incloses les finançades o vençudes que encara tenen aquest estat). Una oportunitat inexistent, pendent, rebutjada o tancada respon `404 Opportunity not available`.
- `DELETE /api/opportunities/{id}/saved`: elimina només el marcador propi; `204` també si no existia. Permet eliminar després d'un canvi d'estat.
- Les dues operacions exigeixen sessió (`401`). No accepten cap identificador d'usuari del client. Un error d'integritat retorna `409` amb rollback.
- `GET /api/opportunities` i `GET /api/opportunities/{id}` inclouen `saved: boolean`. Sense sessió vàlida és `false`; amb sessió només reflecteix la relació del compte autenticat. Les respostes porten `Cache-Control: no-store`.
- La clau primària composta `(user_id, opportunity_id)` evita duplicats. Les claus foranes eliminen els marcadors quan s'elimina el compte o l'oportunitat. El PUT bloqueja la fila de l'oportunitat per validar-ne l'estat i inserir dins de la mateixa transacció.

Exemple de fragment de resposta: `{"id": 15, "saved": true}`. La resta del catàleg i del detall conserven els camps previs.

La llista de guardades amb cerca i filtres és l'abast de #139. La redirecció al login i l'estil dels marcadors corresponen al frontend.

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
