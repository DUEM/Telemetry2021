#include "SendMessage.hpp"
#include "HardwareSerial.h" //for Serial class
#include <SD.h>
#include "util/crc16.h"
#include "SerialDebugMacros.hpp"
#include "StatusMsg.hpp"
#include "src/CANApi/CanApiv04.hpp"
#include "SensorInputs.hpp"
#include "SD.hpp"

// copy of SD stream and radio stream will be logged to serial output.
// only use for debugging purposes. If you want to log to serial, 
// uncomment the below line. It will slow down the system a lot and 
// is not recommended for normal operation due to performance impact.

// #define LOG_TO_SERIAL 

extern CANHelper::Messages::Telemetry::_SystemStatusMessages sysStatus; //reference to sysStatus in StatusMsg.hpp

#define XBeeSerial Serial2
extern CANHelper::CanMsgHandler CANHandler;

// Radio / SD card frame format (unchanged, see Telemetry/README.md):
//   [millis 4B, little-endian][CAN ID 2B, big-endian][DLC 1B][data, DLC bytes]
//   [CRC16 2B, big-endian][0x7E]
// The CRC (AVR _crc16_update, initial value 0xFFFF) covers millis, ID, DLC and data.
#define MAX_DATA_BYTES 8
#define FRAME_HEADER_BYTES 7  // millis (4) + CAN ID (2) + DLC (1)
#define MAX_FRAME_BYTES (FRAME_HEADER_BYTES + MAX_DATA_BYTES + 3)  // + CRC (2) + 0x7E
#define END_OF_FRAME 0x7E

// Radio send queue. HardwareSerial's own send buffer is only 64 bytes, and at
// 115200 baud each 18-byte frame takes 1.6 ms to send, so when a burst of CAN
// frames arrived (about 1 ms apart) XBeeSerial.write() used to wait for room,
// and while it waited the MCP2515's two receive buffers overflowed: about 20%
// of some motor controller messages were lost on the car. Now sendMessage()
// only copies the frame into this queue, and serviceXBee() moves as much as
// the serial send buffer has room for, without waiting. 512 bytes holds about
// 28 frames, plenty for a burst; the average rate (about 115 frames/s,
// 16.4 kbit/s, with the BMS on, 16 Dec 2026) is about a fifth of what the
// 115200 baud serial line can send, so the queue empties between bursts.
// If it is ever full, the whole new frame is left out of the radio stream
// (never part of one) and counted in xbeeDrops; it is still written to the
// SD card.
#define XBEE_QUEUE_BYTES 512
static uint8_t xbeeQueue[XBEE_QUEUE_BYTES];
static uint16_t xbeeHead = 0;   // next byte to send
static uint16_t xbeeCount = 0;  // bytes waiting
uint16_t xbeeDrops = 0;         // frames left out of the radio stream since the last status message

void serviceXBee() {
    /* Send queued radio bytes, only as many as fit in the serial send buffer
     * right now, so this never waits. Called from sendMessage() and from every
     * pass of loop(). */
    int room = XBeeSerial.availableForWrite();
    while (room > 0 && xbeeCount > 0) {
        uint16_t chunk = XBEE_QUEUE_BYTES - xbeeHead;  // up to the end of the queue array
        if (chunk > xbeeCount) chunk = xbeeCount;
        if (chunk > (uint16_t)room) chunk = room;
        XBeeSerial.write(xbeeQueue + xbeeHead, chunk);
        xbeeHead = (xbeeHead + chunk) % XBEE_QUEUE_BYTES;
        xbeeCount -= chunk;
        room -= chunk;
    }
}

static void queueForXBee(const uint8_t* frame, uint8_t len) {
    if (xbeeCount + len > XBEE_QUEUE_BYTES) {
        xbeeDrops++;  // no room for the whole frame: leave it out
        return;
    }
    uint16_t tail = (xbeeHead + xbeeCount) % XBEE_QUEUE_BYTES;
    for (uint8_t i = 0; i < len; i++) {
        xbeeQueue[tail] = frame[i];
        tail = (tail + 1) % XBEE_QUEUE_BYTES;
    }
    xbeeCount += len;
}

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
     * The whole frame is built in one buffer, then queued for the radio
     * (sent without waiting, see serviceXBee above) and for the SD card
     * (written in whole blocks between CAN bursts, see SD.cpp). The bytes
     * sent are exactly as before.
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

    queueForXBee(frame, len);  // radio
    serviceXBee();
    logCANFrame(frame, len);  // SD card log: buffered, written between CAN bursts (SD.cpp)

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
