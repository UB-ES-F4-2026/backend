"""Integració de la llista privada amb cerca, tipus i estats (backend #139)."""
from datetime import UTC, datetime, timedelta

from integration_support import IntegrationTestCase
from app.models.business_opportunity import BusinessSector, BusinessPhase
from app.models.opportunity import Opportunity, OpportunityStatus


class SavedListingTest(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.owner = self.new_actor(promoter=True)
        self.actor = self.new_actor()
        self.other = self.new_actor()

    def create_saved(self, title, *, kind='real_estate', actor=None):
        changes = dict(title=title)
        if kind == 'equity':
            changes.update(type='equity', real_estate=None, business={
                'sector': next(iter(BusinessSector)).value,
                'phase': next(iter(BusinessPhase)).value,
                'pre_investment_valuation_cents': 900_000,
            })
        item = self.create_opportunity(self.owner, publish=True, **changes)
        response = (actor or self.actor).client.put(f"/api/opportunities/{item['id']}/saved")
        self.assertEqual(response.status_code, 204)
        return item['id']

    def listing(self, **params):
        response = self.actor.client.get('/api/opportunities', params=dict(saved_only=True, **params))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        return response.json()

    def test_authentication_and_empty_list(self):
        for headers in ({}, {'Cookie': 'session=invalid'}):
            self.assertEqual(self.anonymous.get('/api/opportunities?saved_only=true', headers=headers).status_code, 401)
        self.assertEqual(self.listing(), [])
        self.expire_session(self.actor.token)
        self.assertEqual(self.actor.client.get('/api/opportunities?saved_only=true').status_code, 401)

    def test_only_own_saved_items_with_same_catalog_contract(self):
        own = self.create_saved('Piso privat')
        self.create_saved('Piso altre', actor=self.other)
        self.create_opportunity(self.owner, publish=True, title='Piso sense marcador')
        rows = self.listing()
        self.assertEqual([x['id'] for x in rows], [own])
        catalog = self.actor.client.get('/api/opportunities').json()
        self.assertEqual(rows[0], next(x for x in catalog if x['id'] == own))
        self.assertTrue(rows[0]['saved'])
        # Un identificador addicional de compte no canvia el compte de la cookie.
        self.assertEqual(self.listing(user_id=self.other.id), rows)
        self.assertEqual(self.actor.client.delete(f'/api/opportunities/{own}/saved').status_code, 204)
        self.assertEqual(self.listing(), [])

    def test_name_search_reuses_accents_case_and_typo_rules_only_within_own_list(self):
        own = self.create_saved('Àtic Girona')
        self.create_saved('Local Madrid')
        self.create_saved('Àtic Barcelona', actor=self.other)
        for query in ('ATIC', 'Àtic', 'Gironb'):
            with self.subTest(query=query):
                self.assertEqual([x['id'] for x in self.listing(name=query)], [own])
        self.assertEqual(self.listing(name='zzzzzzzzzzzzzzzzzzzzzz'), [])
        self.assertEqual(len(self.listing(name='  ')), 2)

    def test_type_filter_combines_with_search(self):
        real = self.create_saved('Projecte Girona')
        equity = self.create_saved('Projecte Girona empresa', kind='equity')
        self.assertEqual([x['id'] for x in self.listing(type='real_estate', name='Girona')], [real])
        self.assertEqual([x['id'] for x in self.listing(type='equity', name='Girona')], [equity])
        self.assertEqual(len(self.listing()), 2)

    def test_retains_funded_expired_and_closed_and_reports_current_status(self):
        expected = {}
        for state in ('funded', 'expired', 'closed'):
            oid = self.create_saved(f'Oportunitat {state}')
            with self.Session() as db:
                item = db.get(Opportunity, oid)
                if state == 'funded':
                    item.committed_cents = item.target_amount_cents
                    item.deadline = datetime.now(UTC) - timedelta(days=1)
                elif state == 'expired':
                    item.deadline = datetime.now(UTC) - timedelta(days=1)
                else:
                    item.status = OpportunityStatus.CLOSED
                    item.date_closed = datetime.now(UTC)
                db.commit()
            expected[oid] = state
            self.assertEqual(self.actor.client.get(f'/api/opportunities/{oid}').status_code, 200)
        self.assertEqual({x['id']: x['funding_status'] for x in self.listing()}, expected)
        catalog_ids = {x['id'] for x in self.actor.client.get('/api/opportunities').json()}
        self.assertFalse(catalog_ids.intersection(expected))

    def test_non_public_items_do_not_leak_after_status_change(self):
        for state in (OpportunityStatus.DRAFT, OpportunityStatus.REJECTED):
            oid = self.create_saved(f'Oportunitat {state.value}')
            with self.Session() as db:
                db.get(Opportunity, oid).status = state
                db.commit()
        self.assertEqual(self.listing(), [])

    def test_invalid_queries(self):
        for query in ({'type': 'unknown'}, {'name': 'x' * 256}, {'saved_only': 'invalid'}):
            response = self.actor.client.get('/api/opportunities', params=dict(saved_only='true') | query)
            self.assertEqual(response.status_code, 422)

    def test_saved_false_keeps_public_catalog_and_new_session_keeps_saved_list(self):
        oid = self.create_saved('Oportunitat persistent')
        public = self.anonymous.get('/api/opportunities?saved_only=false')
        self.assertEqual(public.status_code, 200)
        self.assertFalse(next(x for x in public.json() if x['id'] == oid)['saved'])
        fresh, _ = self.log_in(self.actor.email)
        self.assertEqual([x['id'] for x in fresh.get('/api/opportunities?saved_only=true').json()], [oid])
