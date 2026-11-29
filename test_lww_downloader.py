import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch

import lww_downloader as lww


class TocRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def snapshot(commit):
            return subprocess.check_output(
                ['git', 'show', f'{commit}:j_craniofacial_surg_current.xml'],
                cwd=Path(__file__).parent,
            ).decode()

        cls.full_xml = snapshot('404fdc6c4')
        cls.partial_xml = snapshot('f8b1351c9')
        cls.refreshed_xml = snapshot('de762f72e')
        cls.full = [x.findtext('guid') for x in ET.fromstring(cls.full_xml).findall('channel/item')]
        cls.partial = [x.findtext('guid') for x in ET.fromstring(cls.partial_xml).findall('channel/item')]

    def scrape(self, batches, total=139):
        page = Mock()
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.inner_text.return_value = f'1 - 20 of {total} results'
        option = Mock()
        option.text_content.return_value = '100'
        page.locator.return_value.first.locator.return_value.all.return_value = [option]
        pending = iter(batches)

        def extract(_page, _journal, seen, articles):
            ids = [guid for guid in next(pending) if guid not in seen]
            seen.update(ids)
            articles.extend({'link': guid} for guid in ids)
            return len(ids)

        with patch.object(lww, 'wait_for_cloudflare', return_value=True), \
             patch.object(lww.time, 'sleep'), \
             patch.object(lww, '_extract_articles_from_page', side_effect=extract):
            result = lww.scrape_toc_page(page, 'https://journals.lww.com/jcraniofacialsurgery/toc/current', 'JCS')
        return result, page.goto.call_count

    def test_incident_first_page_empty(self):
        self.assertEqual(self.full[100:], self.partial)
        self.assertEqual(len(self.partial), 39)
        self.assertEqual(self.scrape([[], self.partial]), (([], False), 1))

    def test_partial_both_pages_rejected(self):
        (articles, complete), visits = self.scrape([self.full[:30], self.partial])
        self.assertEqual((len(articles), complete, visits), (69, False, 2))

    def test_full_directory_accepted(self):
        (articles, complete), visits = self.scrape([self.full[:100], self.partial])
        self.assertEqual([x['link'] for x in articles], self.full)
        self.assertEqual((len(articles), complete, visits), (139, True, 2))

    def test_smaller_complete_new_issue_accepted(self):
        (articles, complete), visits = self.scrape([self.partial], total=39)
        self.assertEqual((len(articles), complete, visits), (39, True, 1))

    def test_timestamp_only_no_write_but_changed_directory_written(self):
        with tempfile.TemporaryDirectory() as root:
            path = str(Path(root) / 'feed.xml')
            self.assertTrue(lww.write_toc_if_changed(path, self.full_xml))
            self.assertFalse(lww.write_toc_if_changed(path, self.refreshed_xml))
            self.assertEqual(Path(path).read_text(), self.full_xml)
            self.assertTrue(lww.write_toc_if_changed(path, self.partial_xml))
            self.assertEqual(Path(path).read_text(), self.partial_xml)
