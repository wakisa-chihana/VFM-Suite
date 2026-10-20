from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import IncidentReport


class CobAutomationPageTests(TestCase):
	def setUp(self):
		self.user = get_user_model().objects.create_user(
			username='cob-demo-user',
			email='cob-demo@example.com',
			first_name='COB',
			last_name='Operator',
			password='testpass123',
			is_staff=True,
		)
		self.client.force_login(self.user)

	def test_process_page_uses_live_runner_and_links_to_configuration(self):
		response = self.client.get(reverse('vfmDigitalSystem:cob_automation_process'))

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.context['ws_path'], '/ws/cob/run/live/')
		self.assertContains(response, 'saved COB steps')
		self.assertNotContains(response, 'DEMO')
		self.assertContains(response, reverse('vfmDigitalSystem:cob_automation_config'))

	def test_configuration_page_uses_database_and_links_to_process(self):
		response = self.client.get(reverse('vfmDigitalSystem:cob_automation_config'))

		self.assertEqual(response.status_code, 200)
		self.assertFalse(response.context['demo_mode'])
		self.assertContains(response, reverse('vfmDigitalSystem:cob_automation_process'))


class IncidentReportTrashTests(TestCase):
	def setUp(self):
		self.user = get_user_model().objects.create_user(
			username='tester',
			email='tester@example.com',
			first_name='Test',
			last_name='User',
			password='testpass123',
		)
		self.client.force_login(self.user)

	def create_report(self, **overrides):
		defaults = {
			'ir_ref_no': overrides.pop('ir_ref_no', f"IR-{timezone.now().strftime('%Y%m%d%H%M%S')}") ,
			'report_date': overrides.pop('report_date', timezone.localdate()),
			'branch_department': overrides.pop('branch_department', 'Operations'),
			'incident_description': overrides.pop('incident_description', 'Sample incident'),
			'corrective_actions': overrides.pop('corrective_actions', ''),
			'signatory_name': overrides.pop('signatory_name', 'Test User'),
			'submitted_by': self.user,
			'submitted_at': timezone.now(),
			'status': IncidentReport.STATUS_SUBMITTED,
		}
		defaults.update(overrides)
		return IncidentReport.objects.create(**defaults)

	def test_recent_report_moves_to_trash(self):
		report = self.create_report()

		response = self.client.post(reverse('vfmDigitalSystem:api_incident_report_delete', args=[report.id]))

		self.assertEqual(response.status_code, 200)
		report.refresh_from_db()
		self.assertTrue(report.is_trashed)
		self.assertIsNotNone(report.trashed_at)

	def test_reports_older_than_one_day_cannot_be_trashed(self):
		report = self.create_report(ir_ref_no='IR-OLD-001')
		IncidentReport.objects.filter(pk=report.pk).update(created_at=timezone.now() - timedelta(days=2))

		response = self.client.post(reverse('vfmDigitalSystem:api_incident_report_delete', args=[report.id]))

		self.assertEqual(response.status_code, 400)
		report.refresh_from_db()
		self.assertFalse(report.is_trashed)

	def test_trashed_reports_are_hidden_from_list_api(self):
		active_report = self.create_report(ir_ref_no='IR-ACTIVE-001')
		trashed_report = self.create_report(ir_ref_no='IR-TRASHED-001')
		trashed_report.is_trashed = True
		trashed_report.trashed_at = timezone.now()
		trashed_report.save()

		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_list'))
		payload = response.json()

		self.assertEqual(response.status_code, 200)
		self.assertEqual(payload['count'], 1)
		self.assertEqual(payload['reports'][0]['id'], str(active_report.id))

	def test_dashboard_stats_api(self):
		self.create_report(ir_ref_no='IR-STAT-001')
		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_dashboard_stats'))
		payload = response.json()
		self.assertEqual(response.status_code, 200)
		self.assertTrue(payload['success'])
		self.assertEqual(payload['stats']['total'], 1)

	def test_dashboard_chart_api(self):
		self.create_report(ir_ref_no='IR-CHART-001')
		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_dashboard_chart'))
		payload = response.json()
		self.assertEqual(response.status_code, 200)
		self.assertTrue(payload['success'])
		self.assertEqual(len(payload['labels']), 7)
		self.assertEqual(len(payload['counts']), 7)

	def test_dashboard_table_api(self):
		report = self.create_report(ir_ref_no='IR-TABLE-001')
		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_dashboard_table'))
		payload = response.json()
		self.assertEqual(response.status_code, 200)
		self.assertTrue(payload['success'])
		self.assertEqual(payload['total_count'], 1)
		self.assertEqual(payload['reports'][0]['id'], str(report.id))
		self.assertIn('detail_url', payload['reports'][0])

	def test_dashboard_table_api_search(self):
		self.create_report(ir_ref_no='IR-SEARCH-001', branch_department='Finance Operations')
		self.create_report(ir_ref_no='IR-OTHER-002', branch_department='Human Resources')

		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_dashboard_table'), {'q': 'Finance'})
		payload = response.json()

		self.assertEqual(response.status_code, 200)
		self.assertTrue(payload['success'])
		self.assertEqual(payload['total_count'], 1)
		self.assertEqual(payload['reports'][0]['ir_ref_no'], 'IR-SEARCH-001')
		self.assertEqual(payload['search_query'], 'Finance')

	def test_dashboard_table_api_search_clear(self):
		self.create_report(ir_ref_no='IR-CLEAR-001')

		response = self.client.get(reverse('vfmDigitalSystem:api_incident_reports_dashboard_table'))
		payload = response.json()

		self.assertEqual(response.status_code, 200)
		self.assertEqual(payload['total_count'], 1)
		self.assertEqual(payload['search_query'], '')
