<?php
// Optional: the Windows Live accounts in the party's AD (440-liveboot-directory.md in the
// repository), managed by the portal's admin. They have nothing to do with the portal's own
// users. That doc sets up a root helper behind a socket that only the group www-data may
// connect to; without it the portal shows no Windows Live panel.

const DIRECTORY_SOCKET = '/run/lanparty-aduser.sock';

function directory_available(): bool
{
    return file_exists(DIRECTORY_SOCKET);
}

/** One request to the helper: {"do": list|create|edit|delete, ...}; its JSON answer. */
function directory_call(array $request): array
{
    $sock = @stream_socket_client('unix://' . DIRECTORY_SOCKET, $errno, $errstr, 5);
    if (!$sock) {
        return ['ok' => false, 'error' => 'the Windows Live account helper does not answer'];
    }
    stream_set_timeout($sock, 90);
    // passwords go only over this socket, never into a command line or a URL
    fwrite($sock, json_encode($request) . "\n");
    $answer = json_decode((string) fgets($sock), true);
    fclose($sock);
    return is_array($answer) ? $answer : ['ok' => false, 'error' => 'no answer from the account helper'];
}
