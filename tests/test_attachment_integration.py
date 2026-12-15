from datetime import datetime,timezone

from qq_digest.pipeline import DailyPipeline
from qq_digest.manual_summary import ManualSummaryService,ManualSummaryRequest
from tests.test_attachments import setup_message
from qq_digest.collector.base import Collector


class EmptyCollector(Collector):
    def collect(self,*args):return []
    def discover_groups(self):return []


class SummaryAI:
    def __init__(self):self.inputs=[]
    def chat(self,messages):
        self.inputs.append(messages)
        return {'group_id':11,'overview':'附件概览','main_topics':[],'conclusions':[],'resources':[],'tasks':[],'open_questions':[],'candidates':[]}


def test_daily_and_range_use_attachment_text(tmp_path):
    ar,msg,_=setup_message(tmp_path);ai=SummaryAI()
    run=DailyPipeline(archive=ar,collector=EmptyCollector(),ai_client=ai,report_dir=tmp_path/'reports',max_context_chars=60000,timezone_name='UTC')
    run.run_daily(datetime.now(timezone.utc))
    assert 'hello attachment' in str(ai.inputs[0])
    manual=ManualSummaryService(archive=ar,ai_client=ai,report_dir=tmp_path/'reports',max_context_chars=60000,timezone_name='UTC')
    manual.run(ManualSummaryRequest(group_ids=[11],start_date=msg.timestamp.date(),end_date=msg.timestamp.date()))
    assert 'hello attachment' in str(ai.inputs[-1])
