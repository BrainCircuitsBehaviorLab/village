import logging
import struct

import numpy as np
import serial

logger = logging.getLogger(__name__)


class DataType:
    def __init__(self, name, size):
        self.name = name
        self.size = size

    def __str__(self):
        return self.name


class ArduinoTypes:
    BYTE = DataType("byte", 1)
    CHAR = DataType("char", 1)
    UINT8 = DataType("uint8", 1)
    INT16 = DataType("int16", 2)
    UINT16 = DataType("uint16", 2)
    UINT32 = DataType("uint32", 4)
    UINT64 = DataType("uint64", 8)
    FLOAT32 = DataType("float32", 4)
    FLOAT64 = DataType("float64", 8)

    @staticmethod
    def get_array(array, dtype):
        if dtype == ArduinoTypes.CHAR or dtype == ArduinoTypes.UINT8:
            return ArduinoTypes.get_uint8_array(array)
        elif dtype == ArduinoTypes.UINT16:
            return ArduinoTypes.get_uint16_array(array)
        elif dtype == ArduinoTypes.UINT32:
            return ArduinoTypes.get_uint32_array(array)
        elif dtype == ArduinoTypes.FLOAT32:
            return ArduinoTypes.get_float32_array(array)
        else:
            return None

    @staticmethod
    def get_uint8_array(array):
        return np.array(array, dtype=str(ArduinoTypes.UINT8)).tobytes()

    @staticmethod
    def get_int16_array(array):
        return np.array(array, dtype=str(ArduinoTypes.INT16)).tobytes()

    @staticmethod
    def get_uint16_array(array):
        return np.array(array, dtype=str(ArduinoTypes.UINT16)).tobytes()

    @staticmethod
    def get_uint32_array(array):
        return np.array(array, dtype=str(ArduinoTypes.UINT32)).tobytes()

    @staticmethod
    def get_float32_array(array):
        return np.array(array, dtype="<f4").tobytes()

    @staticmethod
    def get_float(value):
        return struct.pack("<f", value)

    @staticmethod
    def cvt_float32(message_bytes):
        return struct.unpack("<f", message_bytes)[0]

    @staticmethod
    def cvt_float64(message_bytes):
        return struct.unpack("<d", message_bytes)[0]

    @staticmethod
    def cvt_int64(message_bytes):
        return int.from_bytes(message_bytes, byteorder="little")

    @staticmethod
    def cvt_uint32(message_bytes):
        return struct.unpack("<L", message_bytes)[0]

    @staticmethod
    def cvt_uint64(message_bytes):
        return struct.unpack("<Q", message_bytes)[0]


class BpodReadTimeout(serial.SerialException):
    """The Bpod sent fewer bytes than expected before the serial timeout."""


class ArCOM:
    """
    ArCOM is an interface to simplify data transactions between Arduino and Python.

    Every read waits for all the bytes it asks for and raises BpodReadTimeout
    if they do not arrive before the serial timeout. A short read used to come
    back as zeros, and the replies that followed were then read out of step.
    """

    def open(self, serial_port, baudrate=115200, timeout=1):
        self.serial_object = serial.Serial(
            serial_port, baudrate=baudrate, timeout=timeout
        )

        return self

    def close(self):
        """
        Close serial connection
        :return:
        """
        self.serial_object.close()

    def bytes_available(self):
        """
        Number of bytes waiting in the input buffer.

        Raises serial.SerialException if the Bpod is no longer connected, so
        that the caller can report the disconnection.
        """
        try:
            return self.serial_object.in_waiting
        except serial.SerialException:
            raise
        except OSError as e:
            raise serial.SerialException(
                "Bpod connection error. Check the USB cable."
            ) from e

    def write_char(self, value):
        self.serial_object.write(str.encode(value))

    def write_array(self, array):
        self.serial_object.write(array)

    def read_exact(self, size):
        """Reads size bytes, raising BpodReadTimeout if fewer arrive."""
        data = self.serial_object.read(size)
        if len(data) != size:
            raise BpodReadTimeout(
                f"Bpod did not reply in time: expected {size} bytes, got {len(data)}"
            )
        return data

    def read_byte(self):
        return self.read_exact(ArduinoTypes.BYTE.size)

    def read_char(self):
        # latin-1 maps every byte to a character: a stray non-ASCII byte (e.g.
        # the 222 the Bpod sends while waiting for a connection) is returned
        # instead of raising UnicodeDecodeError.
        return self.read_exact(ArduinoTypes.CHAR.size).decode("latin-1")

    def read_uint8(self):
        return self.read_exact(ArduinoTypes.UINT8.size)[0]

    def read_uint16(self):
        return int.from_bytes(
            self.read_exact(ArduinoTypes.UINT16.size), byteorder="little"
        )

    def read_uint32(self):
        return int.from_bytes(
            self.read_exact(ArduinoTypes.UINT32.size), byteorder="little"
        )

    def read_uint64(self):
        return int.from_bytes(
            self.read_exact(ArduinoTypes.UINT64.size), byteorder="little"
        )

    def read_float32(self):
        return struct.unpack("<f", self.read_exact(ArduinoTypes.FLOAT32.size))[0]

    ##############################################################
    ## READ ARRAY ################################################
    ##############################################################

    def read_bytes_array(self, array_len=1):
        data = self.read_exact(array_len)
        return [bytes([b]) for b in data]

    def read_char_array(self, array_len=1):
        return list(self.read_exact(array_len).decode("latin-1")) if array_len else []

    def read_uint8_array(self, array_len=1):
        return list(self.read_exact(array_len)) if array_len else []

    def read_uint16_array(self, array_len=1):
        if not array_len:
            return []
        data = self.read_exact(array_len * ArduinoTypes.UINT16.size)
        return list(struct.unpack(f"<{array_len}H", data))

    def read_uint32_array(self, array_len=1):
        if not array_len:
            return []
        data = self.read_exact(array_len * ArduinoTypes.UINT32.size)
        return list(struct.unpack(f"<{array_len}L", data))

    def read_float32_array(self, array_len=1):
        if not array_len:
            return []
        data = self.read_exact(array_len * ArduinoTypes.FLOAT32.size)
        return list(struct.unpack(f"<{array_len}f", data))
