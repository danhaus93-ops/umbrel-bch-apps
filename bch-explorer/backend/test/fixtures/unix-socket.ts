import net from 'net';

net
  .createServer((socket) => socket.end())
  .listen(process.argv[2], () => {
    process.send?.('listening');
  });
