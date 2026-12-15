# Confirmar una adquisició finançada — backend #148 / US07.2

## Decisió i abast

Decisió del PO en aquest xat (08/12/2026): de moment el moderador confirma
que una operació externa ja s'ha completat. No s'executen transferències
bancàries, pagaments Stripe ni cap altra crida externa. La referència a una
«decisió pendent» que encara figura a GitHub/Trello queda resolta per aquest
acord per a la implementació actual; no s'han editat aquests serveis.

La branca task/148-completar-adquisicio penja de feat/US07-2 amb la #147
integrada (PR #170). Es reutilitzen CurrentModerator, lock_opportunity,
lock_wallet i el marcador acquisition_completed_at creat per la #147.

## Contracte per a frontend #128

`POST /api/moderation/acquisitions/{id}/complete`, amb cookie de sessió:

```json
{"external_operation_confirmed": true}
```

La confirmació és obligatòria i estrictament booleana true; no s'accepten
imports ni camps addicionals. El frontend l'envia després que el moderador
confirmi l'operació externa. El botó és a la llista; el detall continua sent
només de consulta, segons Trello.

`200` retorna els camps d'AcquisitionRead i acquisition_completed_at i
completed_commitments_count. No s'exposen identitats ni saldos d'altres usuaris.
La resposta porta Cache-Control: no-store. Exemples de camps addicionals:

```json
{"acquisition_completed_at":"2026-12-08T12:00:00Z","completed_commitments_count":4}
```

| Codi | detail | Traducció del frontend |
|---|---|---|
| 401 | Invalid or missing session | Accés denegat segons el flux de sessió |
| 403 | Moderator required | Accés denegat segons la US07.2 |
| 404 | Opportunity not found | L'oportunitat no existeix |
| 409 | Acquisition already completed | Esta adquisición ya se ha completado. |
| 409 | Acquisition not pending | L'oportunitat no està pendent de completar |
| 409 | Inconsistent acquisition commitments / Inconsistent reserved balance | No se ha podido completar la adquisición. Inténtalo de nuevo. |
| 409 | Acquisition completion conflict | No se ha podido completar la adquisición. Inténtalo de nuevo. |
| 422 | Validació de FastAPI/Pydantic | Cal confirmació vàlida i identificador enter |

Èxit: «La adquisición se ha completado correctamente.» Un error inesperat
retorna 500 sense dades internes i fa rollback. La UI pot tornar a consultar
la llista en reintentar o si es perd la resposta: repetir no consumeix més saldo.

## Transacció i concurrència

Es bloqueja l'oportunitat amb SELECT FOR UPDATE i es valida que sigui finançada
(publicada i amb l'objectiu assolit), sense compleció prèvia. El venciment
posterior a assolir l'objectiu no la invalida. Es comprova que la suma de
compromisos vigents coincideixi amb committed_cents. S'agrupen imports per
usuari, inclosa l'aportació inicial; els compromisos retirats no es consumeixen.
Els wallets es bloquegen amb lock_wallet per user_id ascendent i després els
compromisos per id: dues adquisicions amb inversors compartits no canvien
l'ordre de bloqueig. Es valida saldo reservat suficient a tots els comptes
abans de modificar-ne cap.

En un únic commit es redueix Wallet.committed_cents, s'informa
Commitment.completed_at i Opportunity.acquisition_completed_at amb la mateixa
data UTC. Available_cents i el capital finançat històric es conserven. No
s'abona l'import al promotor: la transferència és externa. Tota excepció fa
rollback de tots els marcadors i saldos. La segona compleció espera el bloqueig
i rep 409 quan la primera ha acabat.

## Persistència i cartera

Migració 9d02671c9468 sobre 6f285a8c33c6: completed_at nullable a commitments,
amb zona horària i restricció que impedeix estar retirat i completat alhora.
Les reserves existents queden a NULL. Downgrade elimina restricció i columna;
perd la data de compleció, però conserva els registres financers.

GET /api/me/commitments conserva les inversions completades a investments, una
per oportunitat, i només deixa a commitments els compromisos reservats
(US08.3, vegeu [DISTRIBUTIONS.md](DISTRIBUTIONS.md#imports-rebuts-per-linversor--us083)).
No es poden retirar. total_committed_cents només suma les reserves no completades
i continua concordant amb Mi saldo. commitments_count només compta els compromisos
reservats; funding_status continua descrivint el finançament i completed_at
descriu la inversió completada.
La regla de la #147 ja elimina les completades de la llista i del panell.

## Proves i seed

Les unitàries cobreixen confirmació estricta, estats, duplicat, agrupació i
inconsistències; les d'integració cobreixen saldos i historial dels dos tipus,
retirats i aportació inicial, altres reserves, sessió i rol, fallades de commit,
errors inesperats i concurrència real sobre PostgreSQL. Es prova la migració
reversible mentre no hi hagi inversions completades, el bloqueig del downgrade quan ja n’hi ha i la restricció. El seed crea dos comptes sintètics independents,
finança i completa una immobiliària i una empresa per les API reals i verifica
historial, reserves consumides, exclusió del panell i duplicats. No altera
les xifres dels comptes existents ni completa la pendent de la #147.
