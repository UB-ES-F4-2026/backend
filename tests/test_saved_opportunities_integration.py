"""Integració HTTP i PostgreSQL de les oportunitats guardades (US02.4)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from integration_support import IntegrationTestCase, opportunity_body
from app.models.opportunity import Opportunity, OpportunityStatus
from app.models.saved_opportunity import SavedOpportunity


class SavedOpportunitiesTest(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.new_actor(promoter=True)
        self.actor = self.new_actor()
        self.other = self.new_actor()
        self.opportunity = self.create_opportunity(self.owner, publish=True)
        self.id = self.opportunity['id']
        self.url = f'/api/opportunities/{self.id}/saved'

    def saved_rows(self):
        with self.Session() as db:
            return list(db.scalars(select(SavedOpportunity).where(
                SavedOpportunity.opportunity_id == self.id)))

    def test_authentication(self):
        for method in ('put', 'delete'):
            response = getattr(self.anonymous, method)(self.url)
            self.assertEqual(response.status_code, 401)
        self.assertEqual(self.saved_rows(), [])

    def test_save_is_persistent_idempotent_and_private(self):
        for _ in range(2):
            response = self.actor.client.put(self.url)
            self.assertEqual((response.status_code, response.content), (204, b''))
        self.assertEqual([x.user_id for x in self.saved_rows()], [self.actor.id])
        for client, saved in ((self.actor.client, True), (self.other.client, False),
                              (self.anonymous, False)):
            detail = client.get(f'/api/opportunities/{self.id}')
            self.assertEqual(detail.status_code, 200)
            self.assertIs(detail.json()['saved'], saved)
            catalog = client.get('/api/opportunities')
            item = next(x for x in catalog.json() if x['id'] == self.id)
            self.assertIs(item['saved'], saved)
            self.assertEqual(catalog.headers['cache-control'], 'no-store')
            self.assertEqual(detail.headers['cache-control'], 'no-store')
        _, token = self.log_in(self.actor.email)
        client = self.new_client()
        self.assertTrue(client.get(f'/api/opportunities/{self.id}',
            headers={'Cookie': f'session={token}'}).json()['saved'])

    def test_delete_is_private_and_idempotent(self):
        self.actor.client.put(self.url)
        self.other.client.delete(self.url)
        self.assertEqual(len(self.saved_rows()), 1)
        for _ in range(2):
            self.assertEqual(self.actor.client.delete(self.url).status_code, 204)
        self.assertEqual(self.saved_rows(), [])
        self.assertFalse(self.actor.client.get(f'/api/opportunities/{self.id}').json()['saved'])

    def test_only_published_can_be_saved_but_closed_can_be_removed(self):
        self.actor.client.put(self.url)
        for state in (OpportunityStatus.DRAFT, OpportunityStatus.REJECTED, OpportunityStatus.CLOSED):
            with self.Session() as db:
                item = db.get(Opportunity, self.id)
                item.status = state
                item.date_closed = datetime.now(UTC) if state == OpportunityStatus.CLOSED else None
                db.commit()
            self.assertEqual(self.other.client.put(self.url).status_code, 404)
            self.assertEqual(len(self.saved_rows()), 1)
        self.assertTrue(self.actor.client.get(f'/api/opportunities/{self.id}').json()['saved'])
        self.assertEqual(self.actor.client.delete(self.url).status_code, 204)
        self.assertEqual(self.saved_rows(), [])
        self.assertEqual(self.actor.client.put('/api/opportunities/2147483647/saved').status_code, 404)

    def test_expired_or_funded_published_opportunity_can_be_saved(self):
        with self.Session() as db:
            item = db.get(Opportunity, self.id)
            item.deadline = datetime.now(UTC) - timedelta(days=1)
            item.committed_cents = item.target_amount_cents
            db.commit()
        self.assertEqual(self.actor.client.put(self.url).status_code, 204)

    def test_business_detail_has_personal_saved_flag(self):
        body = opportunity_body(type='equity', real_estate=None, business={
            'sector': 'technology', 'phase': 'startup',
            'pre_investment_valuation_cents': 900_000})
        # Els enums del contracte es prenen del model per evitar valors aliens.
        from app.models.business_opportunity import BusinessSector, BusinessPhase
        body['business'].update(sector=next(iter(BusinessSector)).value,
                                phase=next(iter(BusinessPhase)).value)
        response = self.post_opportunity(self.owner.client, body)
        self.assertEqual(response.status_code, 201, response.text)
        oid = response.json()['id']
        self.publish(oid)
        self.assertEqual(self.actor.client.put(f'/api/opportunities/{oid}/saved').status_code, 204)
        self.assertTrue(self.actor.client.get(f'/api/opportunities/{oid}').json()['saved'])
        self.assertFalse(self.other.client.get(f'/api/opportunities/{oid}').json()['saved'])

    def test_simultaneous_saves_do_not_duplicate(self):
        def save(_):
            with self.new_client() as client:
                return client.put(self.url, headers=self.actor.headers).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(save, range(4))), [204] * 4)
        self.assertEqual(len(self.saved_rows()), 1)

    def test_commit_failure_rolls_back(self):
        from sqlalchemy.orm import Session
        with patch.object(Session, 'commit', side_effect=IntegrityError('test', {}, Exception())):
            # L'autenticació opcional no fa commit, però CurrentUser sí. Per provar
            # la transacció de la ruta s'utilitza l'usuari real ja registrat.
            from app.api.deps import get_current_user
            from app.main import app
            app.dependency_overrides[get_current_user] = lambda: self.actor
            try:
                self.assertEqual(self.actor.client.put(self.url).status_code, 409)
            finally:
                app.dependency_overrides.pop(get_current_user, None)
        self.assertEqual(self.saved_rows(), [])

    def test_database_uniqueness_and_cascade(self):
        self.actor.client.put(self.url)
        with self.Session() as db:
            db.add(SavedOpportunity(user_id=self.actor.id, opportunity_id=self.id))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
            db.delete(db.get(Opportunity, self.id))
            db.commit()
        self.assertEqual(self.saved_rows(), [])

    def test_invalid_identifier(self):
        self.assertEqual(self.actor.client.put('/api/opportunities/no-id/saved').status_code, 422)

    def test_expired_session_cannot_change_markers(self):
        self.actor.client.put(self.url)
        self.expire_session(self.actor.token)
        self.assertEqual(self.actor.client.delete(self.url).status_code, 401)
        self.assertEqual(len(self.saved_rows()), 1)
        self.assertFalse(self.actor.client.get(f'/api/opportunities/{self.id}').json()['saved'])

    def test_delete_failure_keeps_marker(self):
        self.actor.client.put(self.url)
        from sqlalchemy.orm import Session
        from app.api.deps import get_current_user
        from app.main import app
        app.dependency_overrides[get_current_user] = lambda: self.actor
        try:
            with patch.object(Session, 'commit', side_effect=IntegrityError('test', {}, Exception())):
                self.assertEqual(self.actor.client.delete(self.url).status_code, 409)
        finally:
            app.dependency_overrides.pop(get_current_user, None)
        self.assertEqual(len(self.saved_rows()), 1)

    def test_deleting_user_removes_saved_relations(self):
        from app.models.user import User
        from sqlalchemy import delete
        self.actor.client.put(self.url)
        with self.Session() as db:
            db.execute(delete(User).where(User.id == self.actor.id))
            db.commit()
        self.assertEqual(self.saved_rows(), [])
