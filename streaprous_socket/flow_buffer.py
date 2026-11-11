class ReceiveBufferManager:
    def __init__(self, capacity: int) -> None:
        self.M = capacity       # Số ô tối đa trong receive buffer.
        self.rcv_base = 0        # Số hiệu packet kế tiếp cần giao cho app.
        self.rcv_buffer = {}     # Mỗi manager có dict riêng, lưu seq -> payload.
        self.occupied = 0     

    def get_rwnd(self) -> int:
        # Số ô còn trống để receiver quảng bá cho sender.
        return self.M - self.occupied


    def on_packet_arrived(self, seq:int, payload: bytes) -> tuple[str,int]:
        if seq < self.rcv_base or seq in self.rcv_buffer:
            return "DUPLICATE", self.get_rwnd()
        if seq >= self.rcv_base + self.M:
            return "OUT_OF_WINDOW", self.get_rwnd()

        #Th buffer het cho
        if self.occupied > self.M:
            return "BUFFER_FULL",0

        self.rcv_buffer[seq] = payload
        self.occupied += 1

        return "ACCEPT",self.get_rwnd()

    def read_stream(self) -> bytes:
        stream_data = b""

        while self.rcv_base in self.rcv_buffer:
            payload = self.rcv_buffer.pop(self.rcv_base)

            stream_data += payload

            self.rcv_base += 1
            self.occupied -= 1

        return stream_data