/** Loaded before the helper: any way out of the process ends it with a code of its own. */
import dgram from 'node:dgram';
import dns from 'node:dns';
import net from 'node:net';

const refuse = (name) => () => {
	process.stderr.write(`The helper used ${name}.\n`);
	process.exit(86);
};
net.Socket.prototype.connect = refuse('a connection');
net.Server.prototype.listen = refuse('a listening socket');
dgram.createSocket = refuse('a datagram socket');
for (const name of ['lookup', 'resolve', 'resolve4', 'resolve6']) dns[name] = refuse('a name server');
globalThis.fetch = refuse('fetch');
