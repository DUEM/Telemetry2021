#include "SendMessage.hpp"
#include "HardwareSerial.h" //for Serial class
#include <SD.h>
#include "util/crc16.h"
#include "SerialDebugMacros.hpp"
#include "StatusMsg.hpp"
#include "src/CANApi/CanApiv04.hpp"
#include "SensorInputs.hpp"

// copy of SD stream and radio stream will be logged to serial output.
// only use for debugging purposes. If you want to log to serial, 
// uncomment the below line. It will slow down the system a lot and 
// is not recommended for normal operation due to performance impact.

// #define LOG_TO_SERIAL 

extern CANHelper::Messages::Telemetry::_SystemStatusMessages sysStatus; //reference to sysStatus in StatusMsg.hpp

#define XBeeSerial Serial2
extern CANHelper::CanMsgHandler CANHandler;
extern File dataFile;

// Radio / SD card frame format (unchanged, see Telemetry/README.md):
//   [millis 4B, little-endian][CAN ID 2B, big-endian][DLC 1B][data, DLC bytes]
//   [CRC16 2B, big-endian][0x7E]
// The CRC (AVR _crc16_update, initial value 0xFFFF) covers millis, ID, DLC and data.
#define MAX_DATA_BYTES 8
#define FRAME_HEADER_BYTES 7  // millis (4) + CAN ID (2) + DLC (1)
#define MAX_FRAME_BYTES (FRAME_HEADER_BYTES + MAX_DATA_BYTES + 3)  // + CRC (2) + 0x7E
#define END_OF_FRAME 0x7E

void setupSending()
{
  //Serial.begin(230400);
  XBeeSerial.begin(115200);
}

//Sending Data
void sendMessage(CANHelper::Messages::CANMsg& msg) {
    /* Sends a CAN style message to the XBee and logs it to the SD card.
     * By having it in one function we can be sure everything is robust to
     * lack of SD card, for example.
     *
     * The whole frame is built in one buffer and then written with a single
     * call to the radio and a single call to the SD card. (It used to be
     * written one byte at a time, 17 or so calls to each, and each SD card
     * write call has a fixed overhead.) The bytes sent are exactly as before.
     */
    uint8_t frame[MAX_FRAME_BYTES];
    can_frame& castMsg = (can_frame&)msg;
    uint8_t dlc = msg.metadata.dlc;
    if (dlc > MAX_DATA_BYTES) dlc = MAX_DATA_BYTES;  // never overrun frame[]

    // millis: absolute timestamp which the receiver uses, with the latest GPS
    // time fix, to work out when this message was sent (the time difference is
    // calculated on the receiver, in case a GPS time message fails its CRC)
    uint32_t now = millis();
    frame[0] = now & 0xFF;  // little-endian, as the AVR stores a long
    frame[1] = (now >> 8) & 0xFF;
    frame[2] = (now >> 16) & 0xFF;
    frame[3] = (now >> 24) & 0xFF;

    // CAN ID, most significant byte first (11 bit CAN ID, so 0x7FF is the max)
    frame[4] = (msg.metadata.id >> 8) & 0xFF;
    frame[5] = msg.metadata.id & 0xFF;
    frame[6] = dlc;
    for (uint8_t i = 0; i < dlc; i++) {
        frame[FRAME_HEADER_BYTES + i] = castMsg.data[i];
    }

    uint8_t len = FRAME_HEADER_BYTES + dlc;
    uint16_t crc = 0xFFFF;
    for (uint8_t i = 0; i < len; i++) {
        crc = _crc16_update(crc, frame[i]);
    }
    frame[len++] = (crc >> 8) & 0xFF;  // most significant byte first
    frame[len++] = crc & 0xFF;
    frame[len++] = END_OF_FRAME;

    XBeeSerial.write(frame, len);  // radio
    if (dataFile) {
        dataFile.write(frame, len);  // SD card log
    }

#ifdef LOG_TO_SERIAL
    for (uint8_t i = 0; i < len; i++) {
        Serial.print(frame[i], HEX);
        Serial.print(" ");
    }
    Serial.println();
#endif
}

void sendMessage(can_frame& msg) {
  sendMessage((CANHelper::Messages::CANMsg&) msg);
}
