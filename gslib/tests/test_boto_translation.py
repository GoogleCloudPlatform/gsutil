# -*- coding: utf-8 -*-
# Copyright 2026 Google LLC. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for boto_translation.py."""

from __future__ import absolute_import
from __future__ import division
from __future__ import print_function
from __future__ import unicode_literals

import base64
import binascii
import io
import json
import logging
import pickle

from boto.gs.bucket import Bucket as GSBucket
from boto.gs.key import Key as GSKey
from boto.s3.bucket import Bucket as S3Bucket
from boto.s3.key import Key as S3Key
from boto.storage_uri import BucketStorageUri
import six
from six import MovedModule
from six import add_move

from gslib.boto_translation import BotoTranslation
from gslib.cloud_api import ArgumentException
from gslib.cloud_api import CloudApi
from gslib.tests import testcase
from gslib.tests.util import GenerationFromURI as urigen
from gslib.tests.util import GSMockBucketStorageUri
from gslib.utils.cloud_api_helper import GetDownloadSerializationData

add_move(MovedModule('mock', 'mock', 'unittest.mock'))
from six.moves import mock  # pylint: disable=g-import-not-at-top

_REDUCE_CALLED = []


def _RecordReduceCall():
  _REDUCE_CALLED.append(True)
  return 'unexpected'


class _SentinelPayload(object):

  def __reduce__(self):
    return (_RecordReduceCall, ())


def _EncodeKeyPayload(obj):
  return base64.urlsafe_b64encode(json.dumps(obj).encode('utf-8')).decode(
      'ascii')


class TestBotoTranslationSerialization(testcase.GsUtilUnitTestCase):
  """Tests JSON serialization of XML boto keys in BotoTranslation."""

  def _CreateTranslator(self, provider='gs', uri_class=GSMockBucketStorageUri):
    return BotoTranslation(
        uri_class,
        logging.getLogger('test_boto_translation'),
        mock.MagicMock(),
        provider=provider,
    )

  def test_gs_key_roundtrip_without_head_call(self):
    translator = self._CreateTranslator('gs', BucketStorageUri)
    gs_bucket = GSBucket(connection=mock.MagicMock(debug=0), name='gs-bucket')
    src_key = GSKey(bucket=gs_bucket, name='dir/obj.txt', generation='1234567')
    src_key.size = 42

    obj_metadata = translator._BotoKeyToObject(
        src_key, fields=['bucket', 'name', 'size', 'generation', 'mediaLink'])
    serialization_data = GetDownloadSerializationData(obj_metadata)

    mock_uri = mock.MagicMock()
    mock_uri.get_bucket.return_value = gs_bucket
    captured = []
    with mock.patch.object(translator, '_StorageUriForBucket',
                           return_value=mock_uri), \
        mock.patch.object(gs_bucket, 'get_key') as mock_get_key, \
        mock.patch.object(translator, '_PerformSimpleDownload',
                          side_effect=lambda s, key, **kw: captured.append(key)):
      translator.GetObjectMedia('gs-bucket', 'dir/obj.txt', io.BytesIO(),
                                serialization_data=serialization_data)

    mock_uri.get_bucket.assert_called_once_with(validate=False)
    mock_get_key.assert_not_called()
    self.assertEqual(captured[0].bucket.name, 'gs-bucket')
    self.assertEqual(captured[0].name, 'dir/obj.txt')
    self.assertEqual(captured[0].size, 42)
    self.assertEqual(captured[0].generation, '1234567')

  def test_s3_key_roundtrip_preserves_version_id(self):
    translator = self._CreateTranslator('s3', BucketStorageUri)
    s3_bucket = S3Bucket(connection=mock.MagicMock(debug=0), name='s3-bucket')
    src_key = S3Key(bucket=s3_bucket, name='s3-obj.bin')
    src_key.size = 99
    src_key.version_id = 'v-abc-999'

    obj_metadata = translator._BotoKeyToObject(
        src_key, fields=['bucket', 'name', 'size', 'mediaLink'])
    serialization_data = GetDownloadSerializationData(obj_metadata)

    mock_uri = mock.MagicMock()
    mock_uri.get_bucket.return_value = s3_bucket
    captured = []
    with mock.patch.object(translator, '_StorageUriForBucket',
                           return_value=mock_uri), \
        mock.patch.object(s3_bucket, 'get_key') as mock_get_key, \
        mock.patch.object(translator, '_PerformSimpleDownload',
                          side_effect=lambda s, key, **kw: captured.append(key)):
      translator.GetObjectMedia('s3-bucket', 's3-obj.bin', io.BytesIO(),
                                serialization_data=serialization_data)

    mock_get_key.assert_not_called()
    self.assertEqual(captured[0].size, 99)
    self.assertEqual(captured[0].version_id, 'v-abc-999')

  def test_resumable_download_and_generation_fallbacks(self):
    gs_translator = self._CreateTranslator('gs', BucketStorageUri)
    gs_bucket = GSBucket(connection=mock.MagicMock(debug=0), name='gs-bucket')
    gs_payload = json.dumps({
        'url': _EncodeKeyPayload({
            'bucket': 'gs-bucket', 'name': 'obj.bin', 'size': 10,
            'generation': '', 'version_id': None,
        }),
        'total_size': 10,
    })
    gs_uri = mock.MagicMock()
    gs_uri.get_bucket.return_value = gs_bucket
    captured = []
    with mock.patch.object(gs_translator, '_StorageUriForBucket',
                           return_value=gs_uri), \
        mock.patch.object(
            gs_translator, '_PerformResumableDownload',
            side_effect=lambda fp, sb, eb, key, **kw: captured.append(key)):
      gs_translator.GetObjectMedia(
          'gs-bucket', 'obj.bin', io.BytesIO(), generation='999',
          download_strategy=CloudApi.DownloadStrategy.RESUMABLE,
          serialization_data=gs_payload)
    self.assertEqual(captured[0].generation, '999')

    s3_translator = self._CreateTranslator('s3', BucketStorageUri)
    s3_bucket = S3Bucket(connection=mock.MagicMock(debug=0), name='s3-bucket')
    s3_payload = json.dumps({
        'url': _EncodeKeyPayload({
            'bucket': 's3-bucket', 'name': 'obj.bin', 'size': 10,
            'generation': None, 'version_id': None,
        }),
        'total_size': 10,
    })
    s3_uri = mock.MagicMock()
    s3_uri.get_bucket.return_value = s3_bucket
    with mock.patch.object(s3_translator, '_StorageUriForBucket',
                           return_value=s3_uri):
      s3_key, _ = s3_translator._ParseSerializationData(
          s3_payload, bucket_name='s3-bucket', object_name='obj.bin',
          generation='v-fallback')
    self.assertEqual(s3_key.version_id, 'v-fallback')

  def test_mock_storage_uri_roundtrip_with_user_project_no_mutation(self):
    bucket_uri = self.CreateBucket()
    self.CreateObject(bucket_uri=bucket_uri,
                      object_name='sample.txt',
                      contents=b'hello mock world')
    translator = self._CreateTranslator('gs', GSMockBucketStorageUri)
    obj_metadata = translator.GetObjectMetadata(
        bucket_uri.bucket_name, 'sample.txt',
        fields=['bucket', 'name', 'size', 'mediaLink'])
    serialization_data = GetDownloadSerializationData(
        obj_metadata, user_project='billing-proj')

    out_stream = io.BytesIO()
    translator.GetObjectMedia(bucket_uri.bucket_name, 'sample.txt', out_stream,
                              serialization_data=serialization_data)
    self.assertEqual(out_stream.getvalue(), b'hello mock world')

    tampered = json.dumps({
        'url': _EncodeKeyPayload({
            'bucket': bucket_uri.bucket_name, 'name': 'sample.txt',
            'size': 999999, 'generation': None, 'version_id': None,
        }),
        'total_size': 999999,
    })
    key, _ = translator._ParseSerializationData(
        tampered, bucket_name=bucket_uri.bucket_name, object_name='sample.txt')
    self.assertEqual(key.size, len(b'hello mock world'))

  def test_pickled_invalid_and_mismatched_serialization_data_rejected(self):
    del _REDUCE_CALLED[:]
    translator = self._CreateTranslator()
    legacy_blob = binascii.b2a_base64(
        pickle.dumps(_SentinelPayload(), pickle.HIGHEST_PROTOCOL))
    if six.PY3:
      legacy_blob = legacy_blob.decode('ascii')

    bad_payloads = [
        json.dumps({'url': legacy_blob, 'total_size': 0}),
        'not-json',
        json.dumps({'url': _EncodeKeyPayload([]), 'total_size': 0}),
        json.dumps({
            'url': _EncodeKeyPayload({'bucket': '', 'name': 'obj'}),
            'total_size': 0,
        }),
        json.dumps({
            'url': _EncodeKeyPayload({'bucket': 'other-b', 'name': 'obj'}),
            'total_size': 0,
        }),
        json.dumps({
            'url': _EncodeKeyPayload({'bucket': 'b', 'name': 'other-obj'}),
            'total_size': 0,
        }),
    ]
    for payload in bad_payloads:
      with self.assertRaises(ArgumentException):
        translator.GetObjectMedia('b', 'obj', io.BytesIO(),
                                  serialization_data=payload)
    self.assertEqual(_REDUCE_CALLED, [])

  def test_invalid_generation_version_id_and_sizes_rejected(self):
    gs_translator = self._CreateTranslator('gs', BucketStorageUri)
    bad_gs_generations = ['123&acl', '123?x=1', 'abc', -1, True, ['123']]
    for bad_gen in bad_gs_generations:
      payload = json.dumps({
          'url': _EncodeKeyPayload({
              'bucket': 'b', 'name': 'obj', 'size': 10, 'generation': bad_gen,
          }),
          'total_size': 10,
      })
      with self.assertRaises(ArgumentException):
        gs_translator.GetObjectMedia('b', 'obj', io.BytesIO(),
                                     serialization_data=payload)

    gs_mismatch = json.dumps({
        'url': _EncodeKeyPayload({
            'bucket': 'b', 'name': 'obj', 'size': 10, 'generation': '222',
        }),
        'total_size': 10,
    })
    with self.assertRaises(ArgumentException):
      gs_translator.GetObjectMedia('b', 'obj', io.BytesIO(), generation='111',
                                   serialization_data=gs_mismatch)

    s3_translator = self._CreateTranslator('s3', BucketStorageUri)
    bad_s3_versions = ['v1&acl', 'v1?x=1', 'v1#frag', 'v1 v2', 'v1\n', 123]
    for bad_ver in bad_s3_versions:
      payload = json.dumps({
          'url': _EncodeKeyPayload({
              'bucket': 'b', 'name': 'obj', 'size': 10, 'version_id': bad_ver,
          }),
          'total_size': 10,
      })
      with self.assertRaises(ArgumentException):
        s3_translator.GetObjectMedia('b', 'obj', io.BytesIO(),
                                     serialization_data=payload)

    s3_mismatch = json.dumps({
        'url': _EncodeKeyPayload({
            'bucket': 'b', 'name': 'obj', 'size': 10, 'version_id': 'v2',
        }),
        'total_size': 10,
    })
    with self.assertRaises(ArgumentException):
      s3_translator.GetObjectMedia('b', 'obj', io.BytesIO(), generation='v1',
                                   serialization_data=s3_mismatch)

    valid_url = _EncodeKeyPayload({'bucket': 'b', 'name': 'obj', 'size': 10})
    bad_sizes = [-1, True, False, '10', {}, float('inf'), float('nan')]
    for bad_size in bad_sizes:
      bad_total_payload = json.dumps({
          'url': valid_url, 'total_size': bad_size,
      })
      with self.assertRaises(ArgumentException):
        gs_translator.GetObjectMedia('b', 'obj', io.BytesIO(),
                                     serialization_data=bad_total_payload)
      bad_key_size_payload = json.dumps({
          'url': _EncodeKeyPayload({
              'bucket': 'b', 'name': 'obj', 'size': bad_size,
          }),
          'total_size': 10,
      })
      with self.assertRaises(ArgumentException):
        gs_translator.GetObjectMedia('b', 'obj', io.BytesIO(),
                                     serialization_data=bad_key_size_payload)


class TestBotoTranslationIntegration(testcase.GsUtilIntegrationTestCase):
  """Integration tests for XML key serialization in BotoTranslation."""

  def test_xml_serialized_download_one_shot_and_resumable(self):
    contents = b'xml serialization e2e payload ' * 64
    bucket_uri = self.CreateBucket()
    obj_uri = self.CreateObject(bucket_uri=bucket_uri,
                                object_name='sample.bin',
                                contents=contents)

    obj_metadata = self.xml_api.GetObjectMetadata(
        bucket_uri.bucket_name,
        obj_uri.object_name,
        fields=['bucket', 'name', 'size', 'generation', 'mediaLink'],
    )
    serialization_data = GetDownloadSerializationData(obj_metadata)

    one_shot_stream = io.BytesIO()
    self.xml_api.GetObjectMedia(
        bucket_uri.bucket_name,
        obj_uri.object_name,
        one_shot_stream,
        download_strategy=CloudApi.DownloadStrategy.ONE_SHOT,
        serialization_data=serialization_data,
    )
    self.assertEqual(one_shot_stream.getvalue(), contents)

    resumable_stream = io.BytesIO()
    self.xml_api.GetObjectMedia(
        bucket_uri.bucket_name,
        obj_uri.object_name,
        resumable_stream,
        start_byte=0,
        end_byte=len(contents) - 1,
        download_strategy=CloudApi.DownloadStrategy.RESUMABLE,
        serialization_data=serialization_data,
    )
    self.assertEqual(resumable_stream.getvalue(), contents)

    del _REDUCE_CALLED[:]
    legacy_blob = binascii.b2a_base64(
        pickle.dumps(_SentinelPayload(), pickle.HIGHEST_PROTOCOL))
    if six.PY3:
      legacy_blob = legacy_blob.decode('ascii')
    pickled_payload = json.dumps({'url': legacy_blob, 'total_size': 0})
    with self.assertRaises(ArgumentException):
      self.xml_api.GetObjectMedia(
          bucket_uri.bucket_name,
          obj_uri.object_name,
          io.BytesIO(),
          serialization_data=pickled_payload,
      )
    self.assertEqual(_REDUCE_CALLED, [])

  def test_xml_serialized_download_versioned_object(self):
    bucket_uri = self.CreateVersionedBucket()
    uri1 = self.CreateObject(bucket_uri=bucket_uri,
                             object_name='ver.txt',
                             contents=b'version-one',
                             gs_idempotent_generation=0)
    self.CreateObject(bucket_uri=bucket_uri,
                      object_name='ver.txt',
                      contents=b'version-two',
                      gs_idempotent_generation=urigen(uri1))

    v1_metadata = self.xml_api.GetObjectMetadata(
        bucket_uri.bucket_name,
        'ver.txt',
        generation=urigen(uri1),
        fields=['bucket', 'name', 'size', 'generation', 'mediaLink'],
    )
    v1_serialization_data = GetDownloadSerializationData(v1_metadata)

    out_stream = io.BytesIO()
    self.xml_api.GetObjectMedia(
        bucket_uri.bucket_name,
        'ver.txt',
        out_stream,
        serialization_data=v1_serialization_data,
    )
    self.assertEqual(out_stream.getvalue(), b'version-one')
