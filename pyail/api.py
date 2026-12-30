# -*- coding: utf-8 -*-

import json
import logging
import shutil
import sys
import time

from pathlib import Path
from urllib.parse import urljoin, urlsplit
from uuid import UUID, uuid4

import requests

from . import __version__
from .chat import append_messages, chat_export_filename, chat_query_params, languages_for_json, parse_chat_discovery_page, parse_chat_page, raise_chat_api_error
from .core import dump_json_value, encode_and_compress_data, get_data_sha256, sanitize_export_name, write_json, ail_json_default
from .exceptions import (
    AILAuthenticationError, AILConnectionError, AILInvalidURL, AILServerError,
    AILSSLError, AILTimeoutError, NoKey, NoURL, PyAILError, PyAILInvalidFormat,
    PyAILUnexpectedResponse,
)

logger = logging.getLogger('pyail')


def _validate_url(url):
    if url is None or (isinstance(url, str) and not url.strip()):
        raise NoURL('Please provide the URL of your AIL instance.')
    if not isinstance(url, str) or not url.isprintable() or any(c.isspace() for c in url):
        raise AILInvalidURL('Invalid AIL URL.')
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ('http', 'https') or not parts.hostname
                or parts.port == 0 or parts.netloc.endswith(':') or parts.username is not None
                or any(c in url for c in ('?', '#', '\\'))):
            raise AILInvalidURL('Expected an HTTP or HTTPS base URL without credentials, query or fragment.')
    except ValueError:
        raise AILInvalidURL('Invalid AIL hostname or port.') from None
    return url.rstrip('/') + '/'


class _AILSession(requests.Session):
    def resolve_redirects(self, resp, req, **kwargs):
        try:
            yield from super().resolve_redirects(resp, req, **kwargs)
        except ValueError:
            # URL parsing errors can include the server's Location header.
            resp.close()
            raise PyAILUnexpectedResponse('Invalid AIL redirect.', resp.status_code) from None

    def rebuild_auth(self, prepared_request, response):
        """Keep both auth headers on the same origin only, including for 307/308 POSTs."""
        target = urlsplit(prepared_request.url)
        if (target.username is not None or target.scheme != urlsplit(response.url).scheme
                or self.should_strip_auth(response.url, prepared_request.url)):
            raise PyAILUnexpectedResponse('Refusing a cross-origin AIL redirect.', response.status_code)


class PyAIL:
    """Python API for AIL. Construction verifies the connection with an authenticated ping.

    :param url: HTTP or HTTPS base URL of the AIL instance.
    :param key: AIL API key.
    :param ssl: Verify TLS certificates by default, or pass a CA bundle path.
    :param debug: Log the HTTP method, status and elapsed time.
    :param api_version: API version (currently v1).
    :param proxies: Proxy settings for Requests.
    :param cert: Client certificate for Requests.
    :param auth: Reverse proxy authentication for Requests.
    :param tool: Software using PyAIL, included in the user agent.
    :param timeout: Timeout in seconds, a (connect, read) pair or None.
    :param allow_redirects: Follow same-origin redirects when enabled.
    """

    def __init__(self, url, key, ssl=True, debug=False, api_version='v1', proxies=None,
                 cert=None, auth=None, tool=None, timeout=(5, 30), allow_redirects=False):
        self.root_url = _validate_url(url)
        if key is None or (isinstance(key, str) and not key.strip()):
            raise NoKey('Please provide your authorization key.')
        if not isinstance(key, str) or not all('!' <= c <= '~' for c in key):
            raise AILAuthenticationError('Invalid AIL API key format.')

        self.key = key
        self.ssl = ssl
        self.api_version = api_version
        self.proxies = dict(proxies or {})
        self.cert = cert
        self.auth = auth
        self.tool = tool
        self.timeout = timeout
        self.allow_redirects = allow_redirects
        self.api_key_header = 'X-AIL-AUTH' if auth else 'Authorization'

        self._logger = logger
        if debug:
            self._logger = logger.getChild('debug')
            self._logger.setLevel(logging.DEBUG)

        user_agent = f'PyAIL {__version__} - Python {sys.version_info.major}.{sys.version_info.minor}'
        if self.tool:
            user_agent += f' - {self.tool}'

        self.__session = _AILSession()
        self._closed = False
        try:
            self.__session.headers.update({'User-Agent': user_agent, self.api_key_header: key})
            self.__session.auth = auth
            self._validate_connection()
        except BaseException:
            self.close()
            raise

    def close(self):
        """Release pooled connections. Closing an already closed client is safe."""
        if not self._closed:
            self.__session.close()
            self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def _request_ping(self):
        return self._prepare_request('GET', f'api/{self.api_version}/ping')

    def _validate_connection(self):
        response = self._request_ping()
        status = response.status_code
        if status == 400:
            # AIL rejects malformed tokens on this parameterless endpoint with HTTP 400.
            raise AILAuthenticationError('AIL rejected the API key (HTTP 400).', status)
        if status >= 400:
            raise AILServerError.from_status(status)
        result = self._parse_json(response)
        if (status != 200 or not isinstance(result, dict) or result.get('status') != 'pong'
                or 'errors' in result or 'error' in result):
            raise PyAILUnexpectedResponse('Expected an AIL ping response with status "pong".', status)

    #### AIL Server ####

    def ping_ail(self):
        print('WARNING DEPRECATED: Please use ping()')
        return self.ping()

    def ping(self):
        return self._check_json_response(self._request_ping())

    def get_uuid(self):
        response = self._prepare_request('GET', f'api/{self.api_version}/uuid')
        return self._check_json_response(response)

    def get_version(self):
        response = self._prepare_request('GET', f'api/{self.api_version}/version')
        return self._check_json_response(response)

    #### Chats ####

    def get_chat_instances(self, page=1, page_size=50):
        """Get chat instances.

        A chat instance represents a source or platform containing chats.

        :param page: Page number, starting at 1.
        :type page: int
        :param page_size: Number of chat instances per page.
        :type page_size: int
        :return: A dictionary containing ``instances`` and ``pagination``.
        :rtype: dict
        """
        params = {'page': page, 'page_size': page_size}
        response = self._prepare_request('GET', f'api/{self.api_version}/chat/instances', params=params)
        return self._check_json_response(response)

    def get_chats(self, instance_uuid, languages=None, page=1, page_size=50):
        """Get chat instance chats.

        The optional language filter selects chats containing at least one of the
        specified languages.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page: Page number, starting at 1.
        :type page: int
        :param page_size: Number of chats per page.
        :type page_size: int
        :return: A dictionary containing ``instance``, ``chats``, and ``pagination``.
        :rtype: dict
        """
        params = chat_query_params(page, page_size, languages)
        response = self._prepare_request('GET',f'api/{self.api_version}/chat/instances/{instance_uuid}/chats', params=params)
        return self._check_json_response(response)

    def get_chat_messages(self, instance_uuid, id, languages=None, page=1, page_size=500):
        """Get chat messages.

        Messages from subchannels and threads are not included.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param id: ID of the chat.
        :type id: str
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page: Page number, starting at 1.
        :type page: int
        :param page_size: Number of messages per page.
        :type page_size: int
        :return: A dictionary containing ``chat``, ``messages``, and ``pagination``.
        :rtype: dict
        """
        return self._get_chat_container_messages('chat/messages', instance_uuid, id, languages, page, page_size)

    def get_chat_subchannel_messages(self, instance_uuid, id, languages=None, page=1, page_size=500):
        """Get chat subchannel messages.

        Messages from threads are not included.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param id: ID of the subchannel.
        :type id: str
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page: Page number, starting at 1.
        :type page: int
        :param page_size: Number of messages per page.
        :type page_size: int
        :return: A dictionary containing ``subchannel``, ``messages``, and ``pagination``.
        :rtype: dict
        """

        return self._get_chat_container_messages('chat/subchannel/messages', instance_uuid, id, languages, page, page_size)

    def get_chat_thread_messages(self, instance_uuid, id, languages=None, page=1, page_size=500):
        """Get chat thread messages.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param id: ID of the thread.
        :type id: str
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page: Page number, starting at 1.
        :type page: int
        :param page_size: Number of messages per page.
        :type page_size: int
        :return: A dictionary containing ``thread``, ``messages``, and ``pagination``.
        :rtype: dict
        """
        return self._get_chat_container_messages('chat/thread/messages', instance_uuid, id, languages, page, page_size)

    # def get_chat_content(self, instance_uuid, id, languages=None, page_size=500):
    #     """Get a complete chat content, including its subchannels and threads.
    #
    # All independently paginated messages are assembled into one dictionary.
    #
    #     :param instance_uuid: UUID of the chat instance.
    #     :type instance_uuid: str
    #     :param id: ID of the chat.
    #     :type id: str
    #     :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
    #     :type languages: str or sequence or None
    #     :param page_size: Number of messages requested per page for each container.
    #     :type page_size: int
    #     :return: A dictionary containing the chat metadata, messages, subchannels, and threads.
    #     :rtype: dict
    #     """
    #     chat, messages = self._get_all_container_messages(self.get_chat_messages, 'chat', instance_uuid, id, languages, page_size)
    #     result = {
    #         'chat': chat,
    #         'messages': messages,
    #         'subchannels': [],
    #         'threads': [],
    #     }
    #     for child in chat.get('subchannels', []):
    #         subchannel, child_messages = self._get_all_container_messages(
    #             self.get_chat_subchannel_messages, 'subchannel', instance_uuid,
    #             child['id'], languages, page_size
    #         )
    #         exported_subchannel = {
    #             'subchannel': subchannel,
    #             'messages': child_messages,
    #             'threads': [],
    #         }
    #         for thread in subchannel.get('threads', []):
    #             exported_subchannel['threads'].append(
    #                 self._get_complete_thread(instance_uuid, thread['id'], languages, page_size)
    #             )
    #         result['subchannels'].append(exported_subchannel)
    #
    #     for thread in chat.get('threads', []):
    #         result['threads'].append(
    #             self._get_complete_thread(instance_uuid, thread['id'], languages, page_size)
    #         )
    #     return result

    def export_chat(self, instance_uuid, id, output_directory, languages=None, page_size=500):
        """Export a complete chat to a JSON file.

        The export includes the chat's messages, subchannels, and threads. Its filename is based on the sanitized chat ID, and an existing file is overwritten.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param id: ID of the chat.
        :type id: str
        :param output_directory: Directory in which to create the JSON file.
        :type output_directory: str or pathlib.Path
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page_size: Number of messages requested per page for each container.
        :type page_size: int
        :return: Path to the created JSON file.
        :rtype: pathlib.Path
        """
        directory = Path(output_directory)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / chat_export_filename(id)
        with destination.open('w', encoding='utf-8') as export_file:
            self._write_chat_content(export_file, instance_uuid, id, languages, page_size)
            export_file.write('\n')
        return destination

    def export_chat_instance(self, instance_uuid, output_directory,
                             languages=None, page_size=500, discovery_page_size=50):
        """Export every matching chat from an instance to a directory.

        The export contains ``metadata.json`` and a ``chats`` directory with one complete JSON file per chat. An existing instance export is overwritten.

        :param instance_uuid: UUID of the chat instance.
        :type instance_uuid: str
        :param output_directory: Parent directory in which to create the instance directory.
        :type output_directory: str or pathlib.Path
        :param languages: Language filter as a comma-separated string or sequence of BCP 47 language tags.
        :type languages: str or sequence or None
        :param page_size: Number of messages requested per page for each container.
        :type page_size: int
        :param discovery_page_size: Number of chats requested per discovery page.
        :type discovery_page_size: int
        :return: Path to the created instance directory.
        :rtype: pathlib.Path
        """
        export_root = Path(output_directory)
        export_root.mkdir(parents=True, exist_ok=True)
        destination = export_root / sanitize_export_name(instance_uuid, fallback='instance')
        if destination.is_dir():
            shutil.rmtree(destination)
        elif destination.exists():
            destination.unlink()
        first = self.get_chats(
            instance_uuid, languages=languages, page=1,
            page_size=discovery_page_size
        )
        instance, first_chats, page_count = parse_chat_discovery_page(first)
        chats_directory = destination / 'chats'
        chats_directory.mkdir(parents=True)
        mapping = []
        filenames = {}
        metadata = {
            'instance': instance,
            'options': {
                'languages': languages_for_json(languages),
                'page_size': page_size,
                'discovery_page_size': discovery_page_size,
            },
            'chats': mapping,
        }
        metadata_path = destination / 'metadata.json'
        write_json(metadata_path, metadata)

        for page in range(1, page_count + 1):
            if page == 1:
                chats = first_chats
            else:
                response = self.get_chats(
                    instance_uuid, languages=languages, page=page,
                    page_size=discovery_page_size
                )
                _, chats, _ = parse_chat_discovery_page(response)
            for chat in chats:
                chat_id = chat['id']
                filename = chat_export_filename(chat_id)
                if filename in filenames and filenames[filename] != chat_id:
                    stem = filename[:-5]
                    filename = f'{stem}-{uuid4()}.json'
                    while filename in filenames:
                        filename = f'{stem}-{uuid4()}.json'
                filenames[filename] = chat_id
                with (chats_directory / filename).open('w', encoding='utf-8') as export_file:
                    self._write_chat_content(export_file, instance_uuid, chat_id, languages, page_size)
                    export_file.write('\n')
                mapping.append({'id': chat_id, 'filename': f'chats/{filename}'})
                write_json(metadata_path, metadata)
        return destination

    def _get_chat_container_messages(self, endpoint, instance_uuid, container_id, languages, page, page_size):
        params = chat_query_params(page, page_size, languages, instance_uuid=instance_uuid, id=container_id)
        response = self._prepare_request('GET', f'api/{self.api_version}/{endpoint}', params=params)
        return self._check_json_response(response)

    def _write_chat_content(self, export_file, instance_uuid, id, languages, page_size):
        first = self.get_chat_messages(instance_uuid, id, languages=languages, page=1, page_size=page_size)
        chat, _, _ = parse_chat_page(first, 'chat')
        export_file.write('{"chat":')
        dump_json_value(export_file, chat)
        export_file.write(',"messages":')
        self._write_message_pages(
            export_file, first, self.get_chat_messages, 'chat', instance_uuid,
            id, languages, page_size
        )
        export_file.write(',"subchannels":[')
        for index, subchannel in enumerate(chat.get('subchannels', [])):
            if index:
                export_file.write(',')
            self._write_subchannel_content(
                export_file, instance_uuid, subchannel['id'], languages,
                page_size
            )
        export_file.write('],"threads":[')
        for index, thread in enumerate(chat.get('threads', [])):
            if index:
                export_file.write(',')
            self._write_thread_content(
                export_file, instance_uuid, thread['id'], languages, page_size
            )
        export_file.write(']}')

    def _write_subchannel_content(self, export_file, instance_uuid, id, languages, page_size):
        first = self.get_chat_subchannel_messages(instance_uuid, id, languages=languages, page=1, page_size=page_size)
        subchannel, _, _ = parse_chat_page(first, 'subchannel')
        export_file.write('{"subchannel":')
        dump_json_value(export_file, subchannel)
        export_file.write(',"messages":')
        self._write_message_pages(
            export_file, first, self.get_chat_subchannel_messages,
            'subchannel', instance_uuid, id, languages, page_size
        )
        export_file.write(',"threads":[')
        for index, thread in enumerate(subchannel.get('threads', [])):
            if index:
                export_file.write(',')
            self._write_thread_content(
                export_file, instance_uuid, thread['id'], languages, page_size
            )
        export_file.write(']}')

    def _write_thread_content(self, export_file, instance_uuid, id, languages, page_size):
        first = self.get_chat_thread_messages(instance_uuid, id, languages=languages, page=1, page_size=page_size)
        thread, _, _ = parse_chat_page(first, 'thread')
        export_file.write('{"thread":')
        dump_json_value(export_file, thread)
        export_file.write(',"messages":')
        self._write_message_pages(
            export_file, first, self.get_chat_thread_messages, 'thread',
            instance_uuid, id, languages, page_size
        )
        export_file.write('}')

    def _write_message_pages(self, export_file, first, chat_function, metadata_key, instance_uuid, id, languages, page_size):
        _, _, page_count = parse_chat_page(first, metadata_key)
        export_file.write('{')
        current_date = None
        has_message = False
        for page in range(1, page_count + 1):
            response = first if page == 1 else chat_function(instance_uuid, id, languages=languages, page=page, page_size=page_size)
            _, messages, _ = parse_chat_page(response, metadata_key)
            for date_key, values in messages.items():
                if current_date != date_key:
                    if current_date is not None:
                        export_file.write(']')
                    if current_date is not None:
                        export_file.write(',')
                    dump_json_value(export_file, date_key)
                    export_file.write(':[')
                    current_date = date_key
                    has_message = False
                for message in values:
                    if has_message:
                        export_file.write(',')
                    dump_json_value(export_file, message)
                    has_message = True
            export_file.flush()
        if current_date is not None:
            export_file.write(']')
        export_file.write('}')

    def _get_complete_thread(self, instance_uuid, thread_id, languages, page_size):
        thread, messages = self._get_all_container_messages(
            self.get_chat_thread_messages, 'thread', instance_uuid, thread_id,
            languages, page_size
        )
        return {'thread': thread, 'messages': messages}

    def _get_all_container_messages(self, method, metadata_key, instance_uuid, container_id, languages, page_size):
        first = method(instance_uuid, container_id, languages=languages, page=1, page_size=page_size)
        metadata, messages, page_count = parse_chat_page(first, metadata_key)
        for page in range(2, page_count + 1):
            response = method(instance_uuid, container_id, languages=languages, page=page, page_size=page_size)
            _, page_messages, _ = parse_chat_page(response, metadata_key)
            append_messages(messages, page_messages)
        return metadata, messages

    def _get_all_chats(self, instance_uuid, languages, page_size):
        response = self.get_chats(instance_uuid, languages=languages, page=1, page_size=page_size)
        instance, chats, page_count = parse_chat_discovery_page(response)
        for page in range(2, page_count + 1):
            response = self.get_chats(instance_uuid, languages=languages, page=page, page_size=page_size)
            raise_chat_api_error(response)
            try:
                chats.extend(response['chats'])
            except (KeyError, TypeError):
                raise PyAILUnexpectedResponse('Invalid chat discovery response.') from None
        return chats, instance

    ## -- Chats -- ##
    ## -- AIL Server -- ##

    #### AIL Object ####

    def get_object(self, gid=None, *, object_type=None, object_id=None, subtype=None):
        """Get an AIL object by global ID or by its separate fields.

        :param gid: Global ID in the form ``type:subtype:id``, e.g. ``domain::example.org``.
        :param object_type: Object type, required when using separate fields.
        :param object_id: Object identifier, required when using separate fields.
        :param subtype: Optional object subtype.
        :return: The full object response, which may include raw content.
        """
        if gid is not None:
            if any(value is not None for value in (object_type, object_id, subtype)):
                raise PyAILInvalidFormat('Use either gid or the separate object fields.')
            parts = gid.split(':', 2) if isinstance(gid, str) else []
            if len(parts) != 3 or not parts[0].strip() or not parts[2].strip():
                raise PyAILInvalidFormat('Expected a global ID in the form type:subtype:id.')
            params = {'gid': gid}
        else:
            if not all(isinstance(value, str) and value.strip() for value in (object_type, object_id)):
                raise PyAILInvalidFormat('Provide gid or both object_type and object_id.')
            if subtype is not None and not isinstance(subtype, str):
                raise PyAILInvalidFormat('The object subtype must be a string.')
            params = {'type': object_type, 'id': object_id, 'subtype': subtype}
        response = self._prepare_request('GET', f'api/{self.api_version}/object', params=params)
        return self._check_json_response(response)

    #### Investigations ####

    def get_investigation(self, investigation_uuid):
        """Get an investigation and its object references.

        :param investigation_uuid: A UUID instance or a UUID string with or without hyphens.
        """
        try:
            identifier = UUID(str(investigation_uuid)).hex
        except ValueError:
            raise PyAILInvalidFormat('Provide a valid investigation UUID.') from None
        response = self._prepare_request('GET', f'api/{self.api_version}/investigation/{identifier}')
        return self._check_json_response(response)

    ## BEGIN Feed AIL ##
    def feed_json_item(self, data, meta, source, source_uuid, data_sha256=None, default_encoding='UTF-8'):
        dict_to_send = {}
        dict_to_send['data'] = encode_and_compress_data(data)
        if data_sha256:
            dict_to_send['data-sha256'] = data_sha256
        else:
            dict_to_send['data-sha256'] = get_data_sha256(data)
        dict_to_send['meta'] = meta
        dict_to_send['source'] = source
        dict_to_send['source_uuid'] = source_uuid
        dict_to_send['default_encoding'] = default_encoding
        dict_to_send['timestamp'] = int(time.time())
        response = self._prepare_request('POST', f'api/{self.api_version}/import/json/item', data=dict_to_send)
        return self._check_json_response(response)

    # feed json file  -------------------

    # Crawler #
    def get_crawler_stats(self, domain_type=None):
        """Get queue sizes and today's up, down and crawled counts by network.

        :param domain_type: Filter by ``web``, ``onion`` or ``i2p``. Omit for all networks.
        """
        if domain_type not in (None, 'web', 'onion', 'i2p'):
            raise PyAILInvalidFormat('Expected web, onion or i2p as the crawler domain type.')
        params = {'domain_type': domain_type}
        response = self._prepare_request('GET', f'api/{self.api_version}/crawler/stats', params=params)
        return self._check_json_response(response)

    # # TODO: return task uuid + add check status
    def crawl_url(self, url, har=True, screenshot=True, depth_limit=1, frequency=None, cookiejar=None, proxy='force_tor'):
        dict_to_send = {}
        dict_to_send['url'] = url
        dict_to_send['har'] = har
        dict_to_send['screenshot'] = screenshot
        dict_to_send['depth_limit'] = int(depth_limit)
        if cookiejar:
            dict_to_send['cookiejar'] = cookiejar
        # can be set to 'web', 'onion', 'tor' or 'force_tor'
        if proxy:
            dict_to_send['proxy'] = proxy
        # 'monthly', 'weekly', 'daily', 'hourly' or a dict {'minutes': 0, 'hours':0, 'days': 0, 'weeks': 0, 'months': 0}
        if frequency:
            dict_to_send['frequency'] = frequency
        response = self._prepare_request('POST', f'api/{self.api_version}/add/crawler/task', data=dict_to_send)
        return self._check_json_response(response)

    def add_crawler_capture(self, task_uuid, capture_uuid, url, har=False, screenshot=False, depth_limit=1, proxy='force_tor'):
        dict_to_send = {}
        dict_to_send['task_uuid'] = task_uuid
        dict_to_send['capture_uuid'] = capture_uuid
        dict_to_send['url'] = url
        dict_to_send['har'] = har
        dict_to_send['screenshot'] = screenshot
        dict_to_send['depth_limit'] = int(depth_limit)
        # can be set to 'web', 'onion', 'tor' or 'force_tor'
        if proxy:
            dict_to_send['proxy'] = proxy
        response = self._prepare_request('POST', f'api/{self.api_version}/add/crawler/capture', data=dict_to_send)
        return self._check_json_response(response)

    def import_crawler_capture(self, capture=None, capture_file=None):
        """
        Import a crawler capture in Lacus format.

        The Lacus crawler capture is expected to follow the structure:

        {
            "html": <str>,                        # Raw HTML content of the page

            "last_redirected_url": <str>,         # Final resolved URL

            "png": <str | null>,                  # Optional - Base64-encoded screenshot

            "har": <dict | null>,                 # Optional - HAR capture as JSON/dict

            "potential_favicons": <list[str]>,    # Optional - List of base64-encoded icons

            "children": <list[dict]>              # Optional - Recursively embedded captures

        }

        One of the following must be provided:
          • ``capture``: A dictionary in Lacus format.
          • ``capture_file``: Path to a JSON file containing a Lacus capture.

        If ``capture_file`` is provided and ``capture`` is not,
        the file will be read and the parsed JSON used as the capture payload.

        :param capture: (dict) A Lacus-format capture structure.
        :type capture: dict | None
        :param capture_file: (str) Path to a JSON capture file.
        :type capture_file: str | None

        :return: A dict containing the UUID of the imported capture. {"uuid": "<UUID>"}
        :rtype: dict
        """
        if capture_file and not capture:
            with open(capture_file, 'r') as f:
                capture = f.read()
        if not capture:
            raise Exception('capture_file or capture must be provided')
        response = self._prepare_request('POST', f'api/{self.api_version}/import/crawler/capture', data=capture)
        return self._check_json_response(response)

    def import_lacus_cookiejar(self, url, storage):
        dict_to_send = {}
        dict_to_send['url'] = url
        dict_to_send['storage'] = storage
        response = self._prepare_request('POST', f'api/{self.api_version}/lacus/cookiejar/import', data=dict_to_send)
        return self._check_json_response(response)

    def get_crawler_default_user_agent(self):
        response = self._prepare_request('GET', f'api/{self.api_version}/crawler/user-agent/default')
        return self._check_json_response(response)

    def forum_account_login(self, forum_id, account_id, local_storage):
        dict_to_send = {}
        dict_to_send['forum_id'] = forum_id
        dict_to_send['account_id'] = account_id
        dict_to_send['local_storage'] = local_storage
        response = self._prepare_request('POST', f'api/{self.api_version}/forum/crawler/account/login', data=dict_to_send)
        return self._check_json_response(response)

    def onion_lookup(self, onion):
        response = self._prepare_request('GET', f'api/{self.api_version}/lookup/onion/{onion}')
        return self._check_json_response(response)

    ## -- END Feed AIL -- ##

    #### ADMIN ####

    def create_user(self, org_uuid, user_id, role, password=None, otp=True, send_email=True):
        dict_to_send = {'org_uuid': org_uuid, 'id': user_id, 'role': role, 'otp': otp, 'send_email': send_email}
        if password:
            dict_to_send['password'] = password
        response = self._prepare_request('POST', f'api/{self.api_version}/user/create', data=dict_to_send)
        return self._check_json_response(response)

    ## -- ADMIN -- ##

    ## Internal methods ###

    @staticmethod
    def _parse_json(response):
        try:
            return response.json()
        except ValueError:
            if response.status_code >= 400:
                raise AILServerError.from_status(response.status_code) from None
            raise PyAILUnexpectedResponse('Expected a JSON response from AIL.', response.status_code) from None

    def _check_json_response(self, response):
        status = response.status_code
        if status >= 500:
            raise AILServerError.from_status(status)
        result = self._parse_json(response)
        if status >= 400:
            # Existing callers inspect these API errors directly.
            return {'errors': (status, result)}
        if isinstance(result, dict) and result.get('response') is not None:
            result = result['response']
        if not isinstance(result, (dict, list)):
            raise PyAILUnexpectedResponse('Expected a JSON object or array from AIL.', status)
        return result

    def _prepare_request(self, request_type, url, data=None, params=None, output_type='json'):
        if self._closed:
            raise PyAILError('The PyAIL client is closed.')

        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if v is not None}
        if data is not None and not isinstance(data, str):
            data = json.dumps(data, default=ail_json_default)

        headers = {'Accept': f'application/{output_type}', 'Content-Type': f'application/{output_type}'}
        request = requests.Request(request_type, urljoin(self.root_url, url), data=data, params=params, headers=headers)
        start = time.monotonic() if self._logger.isEnabledFor(logging.DEBUG) else None
        try:
            prepared = self.__session.prepare_request(request)
            # Requests can replace Authorization with credentials from .netrc.
            prepared.headers[self.api_key_header] = self.key
            settings = self.__session.merge_environment_settings(
                prepared.url, proxies=self.proxies.copy(), stream=None, verify=self.ssl, cert=self.cert,
            )
            response = self.__session.send(
                prepared, timeout=self.timeout, allow_redirects=self.allow_redirects, **settings,
            )
        except requests.Timeout:
            raise AILTimeoutError('The AIL request timed out.') from None
        except requests.exceptions.SSLError:
            raise AILSSLError('TLS verification or negotiation with AIL failed.') from None
        except (requests.exceptions.InvalidURL, requests.exceptions.InvalidSchema, requests.exceptions.MissingSchema):
            raise AILInvalidURL('Invalid AIL URL.') from None
        except requests.TooManyRedirects:
            raise PyAILUnexpectedResponse('Too many AIL redirects.') from None
        except requests.RequestException:
            raise AILConnectionError('Unable to complete the AIL request.') from None
        except OSError:
            # Requests raises OSError for missing CA bundles and client certificates.
            raise AILSSLError('Unable to load the TLS certificate or CA bundle.') from None

        if start is not None:
            self._logger.debug('%s HTTP %d in %.3f s', request_type, response.status_code, time.monotonic() - start)
        if 300 <= response.status_code < 400:
            raise PyAILUnexpectedResponse('Unexpected redirect from AIL.', response.status_code)
        return response

    def __repr__(self):
        return f'<{self.__class__.__name__}()>'

    #################################################################################
    #################################################################################
    #################################################################################

    # AIL OBJECTS for a tpe ????

    #################################################################################
    #################################################################################
    #################################################################################

    # add_tag(ref_obj, tag)

    # add_investigation / create_investigation
    # add_tracker / create_tracker

    # add_object / create_object -> accept AILObject + dict/json -> type or var like pythonify

    # direct_call but a with better name
