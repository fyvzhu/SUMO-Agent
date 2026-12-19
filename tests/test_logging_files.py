import io
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.infrastructure.logging import configure_logging, logger


class LoggingFilesTests(unittest.TestCase):
    def test_rotation_and_exception_details_are_recorded_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('sys.stdout',io.StringIO()):
                configure_logging(log_dir=Path(directory),rotation=800)
                for _ in range(8):logger.info('operation completed '+'x'*200)
                try:raise RuntimeError('background failed api_key=hidden-value')
                except RuntimeError:logger.exception('operation failed')
                logger.complete();logger.remove()
            files=list(Path(directory).glob('*.log'))
            self.assertGreater(len(files),1)
            text=''.join(p.read_text(encoding='utf-8') for p in files)
            self.assertIn('RuntimeError',text);self.assertIn('operation failed',text)
            self.assertNotIn('hidden-value',text)
        configure_logging()

    def test_console_and_utf8_file_have_context_actual_caller_and_redaction(self):
        with tempfile.TemporaryDirectory() as directory:
            output=io.StringIO()
            with patch('sys.stdout',output):
                configure_logging(log_dir=Path(directory))
                with logger.contextualize(request_id='request-test',job_id='job-test',session_id='session-test'):
                    logging.getLogger('sample.thirdparty').warning('背景失败 password=secret')
                    logger.info('operation succeeded')
                logger.complete()
                configure_logging(log_dir=Path(directory))
                logger.info('single-entry')
                logger.complete()
            file=(Path(directory)/'app.log').read_text(encoding='utf-8')
            self.assertIn('背景失败',file)
            self.assertIn('request=request-test job=job-test session=session-test',file)
            self.assertIn('test_logging_files:test_console',file)
            self.assertNotIn('infrastructure.logging:emit',file)
            self.assertNotIn('secret',file+output.getvalue())
            self.assertEqual(1,file.count('single-entry'))
            logger.remove()
        configure_logging()


    def test_short_console_full_file_and_separate_levels(self):
        with tempfile.TemporaryDirectory() as directory:
            output=io.StringIO()
            try:
                with patch('sys.stdout',output):
                    configure_logging(log_dir=directory)
                    with logger.contextualize(request_id='abcd1234more',job_id='def01234more',session_id='full-session-id'):
                        logger.debug('内部校验步骤')
                        logging.getLogger('httpx2._client').info('HTTP Request: POST https://example.com/private')
                        logging.getLogger('langchain_openai.chat_models._client_utils').info('代理环境提示')
                        logging.getLogger('httpx2._client').warning('远端请求重试')
                        logger.info('[修改准备] 目标道路已确认。')
                        try:
                            raise RuntimeError('无效连接 token=private-value')
                        except RuntimeError:
                            logger.exception('[路网重建] 工具执行失败')
                    with logger.contextualize(request_id='unique01abcdef'):
                        logger.warning('更新凭据 Bearer dummy-access')
                console=output.getvalue()
                detail=(Path(directory)/'app.log').read_text(encoding='utf8')
                self.assertIn('job=def01234',console)
                self.assertIn('req=unique01',console)
                self.assertIn('无效连接',console)
                self.assertIn('远端请求重试',console)
                self.assertNotIn('example.com/private',console+detail)
                self.assertNotIn('代理环境提示',console)
                self.assertIn('代理环境提示',detail)
                self.assertEqual(console.count('工具执行失败'),1)
                for item in ('内部校验步骤','full-session-id','Traceback','def01234more','abcd1234more'):
                    self.assertNotIn(item,console)
                    self.assertIn(item,detail)
                for secret in ('dummy-access','private-value'):
                    self.assertNotIn(secret,console+detail)
            finally:
                configure_logging()

    def test_console_debug_file_info_is_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            output=io.StringIO()
            try:
                with patch('sys.stdout',output):
                    configure_logging('DEBUG',log_dir=directory,file_level='INFO')
                    logger.debug('调试专用')
                    logger.success('结果已保存')
                self.assertIn('调试专用',output.getvalue())
                detail=(Path(directory)/'app.log').read_text(encoding='utf8')
                self.assertNotIn('调试专用',detail)
                self.assertIn('结果已保存',detail)
            finally:
                configure_logging()

    def test_committed_outcome_separates_quality_background_and_traffic(self):
        from backend.simulation.worker import _log_result
        from unittest.mock import Mock
        for data, expected in [
            ({'validation':{'status':'review_required','routeability':{'status':'review_required'}}},'路径探测待复核'),
            ({'background':{'status':'failed'}},'背景转换失败'),
            ({'validation':{'target_met':False}},'实测负载未达目标'),
            ({'vehicle_count':0},'本次需求为零')]:
            sink=Mock()
            _log_result(sink,'测试任务',data,0.5)
            sink.success.assert_not_called()
            self.assertIn(expected,sink.warning.call_args.args)
        sink=Mock()
        _log_result(sink,'测试任务',{'validation':{'status':'pass'}},1.2)
        sink.success.assert_called_once()
        sink.warning.assert_not_called()

    def test_native_calls_have_distinct_purposes(self):
        from backend.infrastructure.sumo.process_runner import _purpose
        for argument, expected in [('--version','版本'),('--plain-output-prefix','导出'),('--node-files','重建')]:
            self.assertIn(expected,_purpose(['netconvert.exe',argument],None))
        self.assertEqual(_purpose(['duarouter.exe'],Path('duarouter.log')), '路径探测')

    def test_failure_step_and_secret_filter(self):
        from backend.simulation.worker import _failure_detail
        from backend.infrastructure.logging import redact
        from backend.infrastructure.sumo.validation import NetworkValidationError
        exc=RuntimeError('netconvert.exe 退出码 1：车道连接无效')
        exc.log_stage='路网重建'
        self.assertEqual(_failure_detail(exc,'技能执行'),('路网重建',str(exc)))
        check=NetworkValidationError('load failed',{'sumo_load':{'status':'fail','error':'缺少路口'}})
        self.assertEqual(_failure_detail(check,'路网校验'),('SUMO 加载检查','缺少路口'))
        line=redact('https://host/path?q=private-token&v=123 Authorization: Bearer hidden-data')
        self.assertIn('https://host/path',line)
        self.assertNotIn('private-token',line)
        self.assertNotIn('hidden-data',line)
