import unittest
import base64
from unittest.mock import Mock,patch
from scholar_alert_reader import core

class GmailCoverage(unittest.TestCase):
    def fetch(self,pages,raws):
        svc=Mock()
        api=svc.users.return_value.messages.return_value
        api.list.return_value.execute.side_effect=pages
        api.get.return_value.execute.side_effect=raws
        with patch.object(core,'gmail_service',return_value=svc):
            result=core.fetch_gmail_messages(None,None,14,0,None,False)
        self.assertIn('newer_than:14d',api.list.call_args.kwargs['q'])
        self.assertEqual(api.list.call_count,len(pages))
        return result[1]

    raw={'raw':base64.urlsafe_b64encode(b'Subject: test\n\nhello').decode()}
    pages=[{'messages':[{'id':'1'}],'nextPageToken':'b'},{'messages':[{'id':'2'}]}]

    def test_pages(self):
        result=self.fetch(self.pages,[self.raw,self.raw])
        self.assertEqual((result['gmail_message_ids'],result['gmail_raw_messages'],result['gmail_failed']),(2,2,0))
    def test_empty_inbox(self):
        self.assertEqual(self.fetch([{}],[])['gmail_raw_messages'],0)
    def test_partial(self):
        for raw in [TimeoutError(),{}]:
            with self.assertRaisesRegex(RuntimeError,'matched=2, read=1, failed=1'):
                self.fetch(self.pages,[raw,self.raw])
    def test_duplicate(self):
        with self.assertRaisesRegex(RuntimeError,'duplicate_ids=1'):
            self.fetch([self.pages[0],{'messages':[{'id':'1'}]}],[self.raw])
    def test_page_loop(self):
        with self.assertRaisesRegex(RuntimeError,'repeated page token'):
            self.fetch([self.pages[0],{'nextPageToken':'b'}],[self.raw])
